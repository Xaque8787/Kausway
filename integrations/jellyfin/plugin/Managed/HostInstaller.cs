using System;
using System.Collections.Generic;
using System.Formats.Tar;
using System.IO;
using System.IO.Compression;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace Jellyfin.Plugin.Kausway.Managed;

/// <summary>Installs immutable Suite host assets from the project's releases; no shell or Python dependency.</summary>
public sealed class HostInstaller
{
    private const long ArchiveLimit = 256L * 1024 * 1024;
    private const long ExtractedLimit = 512L * 1024 * 1024;
    private static readonly HttpClient Downloads = new() { Timeout = TimeSpan.FromMinutes(5) };
    private readonly HttpClient _http;

    /// <summary>Uses a fixed trusted repository; an HTTP client is injectable for deterministic download tests.</summary>
    public HostInstaller(HttpClient? http = null) => _http = http ?? Downloads;

    private sealed record Receipt(string Version, string Target, string ArchiveSha256, string ExecutableSha256);

    /// <summary>Returns a verified cached or newly installed executable; only explicit versions are accepted.</summary>
    public async Task<string> InstallAsync(HostPaths paths, HostPlatform platform, string version, CancellationToken cancellationToken)
    {
        if (!HostOptions.ReleaseVersion.IsMatch(version))
        {
            throw new InvalidOperationException("Invalid pinned Suite release version.");
        }

        paths.Ensure();
        var parent = Path.Combine(paths.Binaries, version);
        HostPaths.PrivateDirectory(parent);
        var destination = Path.Combine(parent, platform.Target);
        var executable = Path.Combine(destination, platform.Executable);
        var receiptPath = Path.Combine(destination, "INSTALL.json");
        if (File.Exists(receiptPath) && File.Exists(executable) && File.Exists(Path.Combine(destination, "BUILD-INFO.json")) &&
            File.Exists(Path.Combine(destination, "licenses", "THIRD-PARTY.json")))
        {
            try
            {
                var receipt = JsonSerializer.Deserialize<Receipt>(await File.ReadAllTextAsync(receiptPath, cancellationToken).ConfigureAwait(false));
                if (receipt is not null && receipt.Version == version && receipt.Target == platform.Target &&
                    receipt.ExecutableSha256 == await HashAsync(executable, cancellationToken).ConfigureAwait(false))
                {
                    MakeExecutable(executable);
                    return executable;
                }
            }
            catch (JsonException)
            {
                // An incomplete cache is replaced only after a new download is fully verified.
            }
        }

        var asset = platform.Asset(version);
        var url = new Uri($"https://github.com/Xaque8787/Kausway/releases/download/suite-v{version}/{asset}");
        var checksum = await DownloadChecksumAsync(new Uri(url.AbsoluteUri + ".sha256"), asset, cancellationToken).ConfigureAwait(false);
        var staging = Path.Combine(parent, ".install-" + Guid.NewGuid().ToString("N"));
        var download = staging + ".download";
        HostPaths.PrivateDirectory(staging);
        try
        {
            await using (var output = new FileStream(download, FileMode.CreateNew, FileAccess.Write, FileShare.None, 81920, true))
            using (var response = await _http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, cancellationToken).ConfigureAwait(false))
            {
                response.EnsureSuccessStatusCode();
                await using var input = await response.Content.ReadAsStreamAsync(cancellationToken).ConfigureAwait(false);
                await CopyBoundedAsync(input, output, ArchiveLimit, cancellationToken).ConfigureAwait(false);
            }

            if (!string.Equals(checksum, await HashAsync(download, cancellationToken).ConfigureAwait(false), StringComparison.OrdinalIgnoreCase))
            {
                throw new InvalidDataException("Host archive checksum mismatch; nothing was installed.");
            }

            await ExtractAsync(download, staging, asset[..^platform.Extension.Length], platform.Extension, cancellationToken).ConfigureAwait(false);
            var installed = Path.Combine(staging, platform.Executable);
            using (var info = JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(staging, "BUILD-INFO.json"), cancellationToken).ConfigureAwait(false)))
            {
                var root = info.RootElement;
                if (root.GetProperty("target").GetString() != platform.Target || root.GetProperty("base_version").GetString() != version ||
                    root.GetProperty("release_track").GetString() != "suite" || root.GetProperty("component").GetString() != "host" ||
                    root.GetProperty("development").GetBoolean())
                {
                    throw new InvalidDataException("Host package identity does not match the selected Suite target/version.");
                }
            }

            if (!File.Exists(installed) || !File.Exists(Path.Combine(staging, "licenses", "THIRD-PARTY.json")))
            {
                throw new InvalidDataException("Host package is missing its executable or notices.");
            }

            MakeExecutable(installed);
            HostPaths.AtomicPrivateWrite(Path.Combine(staging, "INSTALL.json"), JsonSerializer.Serialize(
                new Receipt(version, platform.Target, checksum, await HashAsync(installed, cancellationToken).ConfigureAwait(false))));
            cancellationToken.ThrowIfCancellationRequested();
            var previous = destination + ".previous-" + Guid.NewGuid().ToString("N");
            var hadPrevious = Directory.Exists(destination);
            if (hadPrevious)
            {
                Directory.Move(destination, previous);
            }

            try
            {
                Directory.Move(staging, destination);
            }
            catch
            {
                if (hadPrevious)
                {
                    Directory.Move(previous, destination);
                }

                throw;
            }

            if (hadPrevious)
            {
                Directory.Delete(previous, true);
            }

            return executable;
        }
        finally
        {
            File.Delete(download);
            if (Directory.Exists(staging))
            {
                Directory.Delete(staging, true);
            }
        }
    }

    private async Task<string> DownloadChecksumAsync(Uri uri, string asset, CancellationToken cancellationToken)
    {
        using var response = await _http.GetAsync(uri, HttpCompletionOption.ResponseHeadersRead, cancellationToken).ConfigureAwait(false);
        response.EnsureSuccessStatusCode();
        await using var input = await response.Content.ReadAsStreamAsync(cancellationToken).ConfigureAwait(false);
        using var content = new MemoryStream();
        await CopyBoundedAsync(input, content, 4096, cancellationToken).ConfigureAwait(false);
        var text = System.Text.Encoding.UTF8.GetString(content.ToArray()).Trim();
        var parts = text.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length != 2 || parts[1] != asset || parts[0].Length != 64 || !System.Text.RegularExpressions.Regex.IsMatch(parts[0], "^[0-9a-fA-F]{64}$"))
        {
            throw new InvalidDataException("Invalid adjacent host SHA-256 checksum file.");
        }

        return parts[0].ToLowerInvariant();
    }

    internal static async Task ExtractAsync(string archive, string destination, string expectedRoot, string extension, CancellationToken cancellationToken)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        long total = 0;
        int count = 0;
        async Task Entry(string name, bool directory, long length, Stream? input)
        {
            if (++count > 20000 || length < 0 || length > 128L * 1024 * 1024 || (total += length) > ExtractedLimit)
            {
                throw new InvalidDataException("Host archive exceeds extraction limits.");
            }

            var normalized = name.TrimEnd('/');
            var parts = normalized.Split('/');
            if (parts.Length == 0 || parts[0] != expectedRoot || name.Contains('\\') || name.Contains(':') ||
                Array.Exists(parts, part => part.Length == 0 || part == "." || part == ".." ||
                    part.TrimEnd(' ', '.') != part || System.Text.RegularExpressions.Regex.IsMatch(part, @"[\x00-\x1f<>""|?*]") ||
                    System.Text.RegularExpressions.Regex.IsMatch(part, @"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", System.Text.RegularExpressions.RegexOptions.IgnoreCase)) || !seen.Add(normalized))
            {
                throw new InvalidDataException("Unsafe or duplicate host archive path.");
            }

            if (parts.Length == 1)
            {
                if (!directory)
                {
                    throw new InvalidDataException("Archive root must be a directory.");
                }

                return;
            }

            var relative = string.Join(Path.DirectorySeparatorChar, parts[1..]);
            var target = Path.Combine(destination, relative);
            if (directory)
            {
                Directory.CreateDirectory(target);
                return;
            }

            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            await using var output = new FileStream(target, FileMode.CreateNew, FileAccess.Write, FileShare.None, 81920, true);
            await CopyBoundedAsync(input ?? throw new InvalidDataException("Missing archive entry data."), output, length, cancellationToken).ConfigureAwait(false);
            if (output.Length != length)
            {
                throw new InvalidDataException("Truncated host archive entry.");
            }
        }

        await using var file = File.OpenRead(archive);
        if (extension == ".zip")
        {
            using var zipped = new ZipArchive(file, ZipArchiveMode.Read);
            foreach (var entry in zipped.Entries)
            {
                var type = (entry.ExternalAttributes >> 16) & 0xf000;
                var directory = entry.FullName.EndsWith("/", StringComparison.Ordinal);
                if (type != 0 && type != (directory ? 0x4000 : 0x8000))
                {
                    throw new InvalidDataException("Host archive links/devices are not allowed.");
                }

                using var input = directory ? null : entry.Open();
                await Entry(entry.FullName, directory, entry.Length, input).ConfigureAwait(false);
            }
        }
        else
        {
            await using var gzip = new GZipStream(file, CompressionMode.Decompress);
            using var tar = new TarReader(gzip);
            while (await tar.GetNextEntryAsync(false, cancellationToken).ConfigureAwait(false) is { } entry)
            {
                var directory = entry.EntryType == TarEntryType.Directory;
                if (!directory && entry.EntryType != TarEntryType.RegularFile && entry.EntryType != TarEntryType.V7RegularFile)
                {
                    throw new InvalidDataException("Host archive links/devices are not allowed.");
                }

                await Entry(entry.Name, directory, entry.Length, entry.DataStream).ConfigureAwait(false);
            }
        }
    }

    internal static async Task CopyBoundedAsync(Stream input, Stream output, long limit, CancellationToken cancellationToken)
    {
        var buffer = new byte[81920];
        long total = 0;
        int read;
        while ((read = await input.ReadAsync(buffer, cancellationToken).ConfigureAwait(false)) != 0)
        {
            if ((total += read) > limit)
            {
                throw new InvalidDataException("Host download or archive entry exceeds its size limit.");
            }

            await output.WriteAsync(buffer.AsMemory(0, read), cancellationToken).ConfigureAwait(false);
        }
    }

    private static async Task<string> HashAsync(string path, CancellationToken cancellationToken)
    {
        await using var file = File.OpenRead(path);
        return Convert.ToHexString(await SHA256.HashDataAsync(file, cancellationToken).ConfigureAwait(false)).ToLowerInvariant();
    }

    private static void MakeExecutable(string path)
    {
        if (!OperatingSystem.IsWindows())
        {
            File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        }
    }
}
