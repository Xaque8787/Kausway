using System;
using System.Formats.Tar;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Plugin.Kausway.Configuration;
using Jellyfin.Plugin.Kausway.Managed;
using Xunit;

namespace Jellyfin.Plugin.Kausway.Tests;

public class HostInstallerTests
{
    [Theory]
    [InlineData("linux", Architecture.X64, "x86_64-unknown-linux-musl")]
    [InlineData("linux", Architecture.Arm64, "aarch64-unknown-linux-musl")]
    [InlineData("macos", Architecture.X64, "x86_64-apple-darwin")]
    [InlineData("macos", Architecture.Arm64, "aarch64-apple-darwin")]
    [InlineData("windows", Architecture.X64, "x86_64-pc-windows-msvc")]
    public void MapsOnlySupportedNativeTargets(string os, Architecture architecture, string target)
        => Assert.Equal(target, HostPlatform.Select(os, architecture).Target);

    [Theory]
    [InlineData("windows", Architecture.Arm64)]
    [InlineData("linux", Architecture.Arm)]
    [InlineData("unsupported", Architecture.X64)]
    public void UnsupportedTargetFailsClearly(string os, Architecture architecture)
        => Assert.Throws<InvalidOperationException>(() => HostPlatform.Select(os, architecture));

    [Theory]
    [InlineData("windows", Architecture.X64)]
    [InlineData("linux", Architecture.X64)]
    public async Task InstallsVerifiedArchiveAndReusesCacheWithoutNetwork(string os, Architecture architecture)
    {
        using var directory = new TestDirectory();
        var paths = new HostPaths(directory.Path);
        var platform = HostPlatform.Select(os, architecture);
        var payload = Encoding.UTF8.GetBytes("non-executed host packaging fixture");
        using var handler = new PackageServer(platform, payload);
        using var http = new HttpClient(handler);
        var installer = new HostInstaller(http);
        var installed = await installer.InstallAsync(paths, platform, "0.7.0", CancellationToken.None);
        Assert.Equal(payload, await File.ReadAllBytesAsync(installed));
        Assert.True(File.Exists(System.IO.Path.Combine(System.IO.Path.GetDirectoryName(installed)!, "licenses", "THIRD-PARTY.json")));
        Assert.Equal(2, handler.Requests);
        Assert.Equal(installed, await installer.InstallAsync(paths, platform, "0.7.0", CancellationToken.None));
        Assert.Equal(2, handler.Requests);
        Assert.StartsWith(System.IO.Path.GetFullPath(directory.Path), paths.Data, StringComparison.Ordinal);
        Assert.True(File.Exists(paths.Configuration));
    }

    [Fact]
    public async Task CorruptDownloadDoesNotInstallOrReplaceExistingHost()
    {
        using var directory = new TestDirectory();
        var paths = new HostPaths(directory.Path);
        var platform = HostPlatform.Select("linux", Architecture.X64);
        using var handler = new PackageServer(platform, [1, 2, 3]) { Corrupt = true };
        using var http = new HttpClient(handler);
        await Assert.ThrowsAsync<InvalidDataException>(() => new HostInstaller(http).InstallAsync(paths, platform, "0.7.0", CancellationToken.None));
        Assert.False(File.Exists(System.IO.Path.Combine(paths.Binaries, "0.7.0", platform.Target, platform.Executable)));
        Assert.Empty(Directory.GetFiles(paths.Binaries, "*.download", SearchOption.AllDirectories));
        Assert.Empty(Directory.GetDirectories(paths.Binaries, ".install-*", SearchOption.AllDirectories));
    }

    [Theory]
    [InlineData("../outside")]
    [InlineData("root/../outside")]
    [InlineData("root/C:/outside")]
    [InlineData("root/dir\\outside")]
    [InlineData("root//outside")]
    [InlineData("root/.. /outside")]
    [InlineData("root/directory./outside")]
    [InlineData("root/CON.txt")]
    public async Task ArchiveTraversalIsRejectedBeforeWritingOutsideInstallation(string name)
    {
        using var directory = new TestDirectory();
        var archive = System.IO.Path.Combine(directory.Path, "bad.zip");
        using (var zip = ZipFile.Open(archive, ZipArchiveMode.Create))
        {
            using var output = zip.CreateEntry(name).Open();
            output.WriteByte(1);
        }

        var destination = System.IO.Path.Combine(directory.Path, "extracted");
        Directory.CreateDirectory(destination);
        await Assert.ThrowsAsync<InvalidDataException>(() => HostInstaller.ExtractAsync(archive, destination, "root", ".zip", CancellationToken.None));
        Assert.False(File.Exists(System.IO.Path.Combine(directory.Path, "outside")));
    }

    [Fact]
    public void ExternalModeRemainsDefaultAndManagedModeRejectsExistingDockerOverrides()
    {
        using var directory = new TestDirectory();
        var config = new PluginConfiguration();
        using var http = new HttpClient();
        using var service = new ManagedHostService(new HostPaths(directory.Path), () => config, () => "http://127.0.0.1:8096",
            new HostInstaller(http), name => name == ControlSettings.UrlVariable ? ControlSettings.DefaultUrl : null);
        Assert.Equal("external", config.HostMode);
        Assert.False(config.ManagedHostEnabled);
        service.Validate(config);
        config.HostMode = "managed";
        Assert.Throws<InvalidOperationException>(() => service.Validate(config));
    }

    [Theory]
    [InlineData("https://127.0.0.1:8096")]
    [InlineData("http://user:password@127.0.0.1:8096")]
    [InlineData("http://127.0.0.1:8096/jellyfin")]
    public void OriginValidationMatchesHostCapabilities(string origin)
    {
        var config = new PluginConfiguration { ManagedOrigin = origin };
        Assert.Throws<InvalidOperationException>(() => HostOptions.Read(config, () => "http://127.0.0.1:8096"));
    }
}

internal sealed class TestDirectory : IDisposable
{
    internal TestDirectory()
    {
        Path = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "kausway-plugin-" + Guid.NewGuid().ToString("N") + " space ü");
        Directory.CreateDirectory(Path);
    }

    internal string Path { get; }
    public void Dispose()
    {
        var diagnostics = Environment.GetEnvironmentVariable("KAUSWAY_PLUGIN_TEST_RESULTS");
        var logs = System.IO.Path.Combine(Path, "kausway", "logs");
        if (!string.IsNullOrWhiteSpace(diagnostics) && Directory.Exists(logs))
        {
            var destination = System.IO.Path.Combine(diagnostics, System.IO.Path.GetFileName(Path));
            Directory.CreateDirectory(destination);
            foreach (var file in Directory.GetFiles(logs, "host.log*"))
            {
                File.Copy(file, System.IO.Path.Combine(destination, System.IO.Path.GetFileName(file)), true);
            }
        }

        Directory.Delete(Path, true);
    }
}

internal sealed class PackageServer : HttpMessageHandler
{
    private readonly HostPlatform _platform;
    private readonly byte[] _archive;
    private readonly string _version;
    internal int Requests { get; private set; }
    internal bool Corrupt { get; set; }
    internal bool Unavailable { get; set; }

    internal PackageServer(HostPlatform platform, byte[] executable, string version = "0.7.0")
    {
        _platform = platform;
        _version = version;
        var root = platform.Asset(version)[..^platform.Extension.Length];
        var metadata = JsonSerializer.SerializeToUtf8Bytes(new { target = platform.Target, base_version = version, release_track = "suite", component = "host", development = false });
        using var memory = new MemoryStream();
        if (platform.Extension == ".zip")
        {
            using (var zip = new ZipArchive(memory, ZipArchiveMode.Create, true))
            {
                foreach (var (name, content) in new[] { (platform.Executable, executable), ("BUILD-INFO.json", metadata), ("licenses/THIRD-PARTY.json", Encoding.UTF8.GetBytes("[]")) })
                {
                    using var output = zip.CreateEntry(root + "/" + name).Open();
                    output.Write(content);
                }
            }
        }
        else
        {
            using var compressed = new GZipStream(memory, CompressionLevel.Fastest, true);
            using (var tar = new TarWriter(compressed, true))
            {
                foreach (var (name, content) in new[] { (platform.Executable, executable), ("BUILD-INFO.json", metadata), ("licenses/THIRD-PARTY.json", Encoding.UTF8.GetBytes("[]")) })
                {
                    using var data = new MemoryStream(content);
                    tar.WriteEntry(new PaxTarEntry(TarEntryType.RegularFile, root + "/" + name) { DataStream = data });
                }
            }

            compressed.Dispose();
        }

        _archive = memory.ToArray();
    }

    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        Requests++;
        if (Unavailable) { return Task.FromResult(new HttpResponseMessage(HttpStatusCode.NotFound)); }
        var expected = $"https://github.com/Xaque8787/Kausway/releases/download/suite-v{_version}/" + _platform.Asset(_version);
        Assert.StartsWith(expected, request.RequestUri!.AbsoluteUri, StringComparison.Ordinal);
        var checksum = request.RequestUri.AbsolutePath.EndsWith(".sha256", StringComparison.Ordinal);
        var bytes = checksum
            ? Encoding.UTF8.GetBytes((Corrupt ? new string('0', 64) : Convert.ToHexString(SHA256.HashData(_archive)).ToLowerInvariant()) + "  " + _platform.Asset(_version) + "\n")
            : _archive;
        return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK) { Content = new ByteArrayContent(bytes) });
    }
}
