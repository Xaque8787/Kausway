using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Plugin.Kausway.Configuration;
using Jellyfin.Plugin.Kausway.Managed;
using Xunit;

namespace Jellyfin.Plugin.Kausway.Tests;

public sealed class NativeHostFactAttribute : FactAttribute
{
    public NativeHostFactAttribute()
    {
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("KAUSWAY_TEST_HOST")) ||
            string.IsNullOrEmpty(Environment.GetEnvironmentVariable("KAUSWAY_TEST_CLIENT")))
        {
            Skip = "Set KAUSWAY_TEST_HOST and KAUSWAY_TEST_CLIENT to matching native host/client binaries.";
        }
    }
}

public class ManagedHostAcceptanceTests
{
    [NativeHostFact]
    public async Task VerifiedInstallPairRestartAndNewJellyfinLifetimeRetainCredentials()
    {
        using var directory = new TestDirectory();
        await using var origin = new RangeOrigin();
        await using var bridge = new AddressBridge();
        var platform = HostPlatform.Detect();
        var host = Environment.GetEnvironmentVariable("KAUSWAY_TEST_HOST")!;
        var client = Environment.GetEnvironmentVariable("KAUSWAY_TEST_CLIENT")!;
        using var versionProcess = Process.Start(new ProcessStartInfo(host, "--version") { UseShellExecute = false, RedirectStandardOutput = true })!;
        var version = (await versionProcess.StandardOutput.ReadToEndAsync()).Trim().Split(' ')[^1];
        await versionProcess.WaitForExitAsync();
        Assert.Equal(0, versionProcess.ExitCode);
        var paths = new HostPaths(directory.Path);
        using var packages = new PackageServer(platform, await File.ReadAllBytesAsync(host), version);
        using var http = new HttpClient(packages);
        var installer = new HostInstaller(http);
        var config = new PluginConfiguration { HostMode = "managed", ManagedHostEnabled = true, ManagedHostVersion = version, ManagedRelayUrl = "none" };
        var clientData = Path.Combine(directory.Path, "client data ü");
        byte[] credentials;
        string endpoint;
        string devices;
        byte[] identity;
        int firstPid;
        using (var service = Service())
        {
            try
            {
                await service.StartAsync(CancellationToken.None);
                await Running(service);
                using var status = await Status(service);
                endpoint = status.RootElement.GetProperty("endpoint_id").GetString()!;
                bridge.Target = Endpoint(status);
                firstPid = OwnerPid(paths);
                var reply = await service.SendAsync(HttpMethod.Post, "invitations", "{\"label\":\"Plugin acceptance\"}", CancellationToken.None);
                Assert.Equal(201, reply.StatusCode);
                using var invitation = JsonDocument.Parse(reply.Body);
                var link = StableAddress(invitation.RootElement.GetProperty("link").GetString()!, bridge.Port);
                await Client(client, clientData, "pair", link);
                await Fetch(client, clientData);
                credentials = await File.ReadAllBytesAsync(Path.Combine(clientData, "host.json"));
                identity = await File.ReadAllBytesAsync(Path.Combine(paths.Data, "identity.key"));
                devices = (await service.SendAsync(HttpMethod.Get, "devices", null, CancellationToken.None)).Body;
                service.NotifyConfigurationChanged(); // Same lifecycle operation used by dashboard Restart.
                await Wait(() => service.Status.State == "running" && OwnerPid(paths) != firstPid);
                using var restarted = await Status(service);
                Assert.Equal(endpoint, restarted.RootElement.GetProperty("endpoint_id").GetString());
                bridge.Target = Endpoint(restarted);
                await Fetch(client, clientData);
                Assert.Equal(credentials, await File.ReadAllBytesAsync(Path.Combine(clientData, "host.json")));
                var retainedPid = OwnerPid(paths);
                packages.Unavailable = true;
                config.ManagedHostVersion = "0.7.999";
                service.NotifyConfigurationChanged();
                await Wait(() => service.Status.Error is not null);
                Assert.Equal("running", service.Status.State);
                Assert.Equal(retainedPid, OwnerPid(paths));
                await Fetch(client, clientData);
                packages.Unavailable = false;
                config.ManagedHostVersion = version;
                service.NotifyConfigurationChanged();
                await Wait(() => service.Status.State == "running" && service.Status.Error is null && OwnerPid(paths) != retainedPid);
                using var restored = await Status(service);
                bridge.Target = Endpoint(restored);
                var crashedPid = OwnerPid(paths);
                using (var crashed = Process.GetProcessById(crashedPid)) { crashed.Kill(); await crashed.WaitForExitAsync(); }
                await Wait(() => service.Status.State == "running" && OwnerPid(paths) != crashedPid);
                using var recovered = await Status(service);
                bridge.Target = Endpoint(recovered);
                await Fetch(client, clientData);
                Assert.Equal(endpoint, recovered.RootElement.GetProperty("endpoint_id").GetString());
            }
            finally
            {
                await service.StopAsync(CancellationToken.None);
            }
        }

        Assert.False(File.Exists(paths.Ownership));
        // A new service instance models Jellyfin shutting down and starting with the same config volume.
        using (var service = Service())
        {
            try
            {
                await service.StartAsync(CancellationToken.None);
                await Running(service);
                using var status = await Status(service);
                Assert.Equal(endpoint, status.RootElement.GetProperty("endpoint_id").GetString());
                bridge.Target = Endpoint(status);
                await Fetch(client, clientData);
                Assert.Equal(identity, await File.ReadAllBytesAsync(Path.Combine(paths.Data, "identity.key")));
                Assert.Equal(credentials, await File.ReadAllBytesAsync(Path.Combine(clientData, "host.json")));
                Assert.Equal(devices, (await service.SendAsync(HttpMethod.Get, "devices", null, CancellationToken.None)).Body);
                Assert.Equal(3, packages.Requests); // Two successful download requests, one failed update, then cache reuse.
                config.ManagedHostEnabled = false;
                service.NotifyConfigurationChanged();
                await Wait(() => service.Status.State == "stopped");
                Assert.Equal(503, (await service.SendAsync(HttpMethod.Get, "status", null, CancellationToken.None)).StatusCode);
            }
            finally
            {
                await service.StopAsync(CancellationToken.None);
            }
        }

        ManagedHostService Service() => new(paths, () => config, () => origin.Url, installer, _ => null);
    }

    [NativeHostFact]
    public async Task RecoversOnlyTheRecordedSurvivingHostAndReleasesItsLocks()
    {
        using var directory = new TestDirectory();
        await using var origin = new RangeOrigin();
        var paths = new HostPaths(directory.Path);
        paths.Ensure();
        var executable = Environment.GetEnvironmentVariable("KAUSWAY_TEST_HOST")!;
        var start = new ProcessStartInfo(executable)
        {
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
        };
        foreach (var key in start.Environment.Keys.Where(key => key.StartsWith("KAUSWAY_", StringComparison.OrdinalIgnoreCase)).ToArray())
        {
            start.Environment.Remove(key);
        }

        foreach (var arg in new[] { "serve", "--config", paths.Configuration, "--data-dir", paths.Data,
                     "--origin", origin.Url, "--relay-url", "none", "--control-listen", "127.0.0.1:0" })
        {
            start.ArgumentList.Add(arg);
        }

        using var surviving = Process.Start(start)!;
        var stdout = surviving.StandardOutput.ReadToEndAsync();
        var stderr = surviving.StandardError.ReadToEndAsync();
        try
        {
            await Wait(() => File.Exists(paths.Address) && File.Exists(paths.Token));
            HostPaths.AtomicPrivateWrite(paths.Ownership, JsonSerializer.Serialize(new
            {
                Pid = surviving.Id,
                StartedUtcTicks = surviving.StartTime.ToUniversalTime().Ticks,
                Executable = surviving.MainModule!.FileName,
                EndpointId = (string?)null,
            }));
            await using var recovery = new HostProcess(paths);
            await recovery.RecoverAsync(CancellationToken.None);
            await surviving.WaitForExitAsync();
            Assert.Equal(0, surviving.ExitCode); // Authenticated graceful shutdown, not a forced kill.
            Assert.False(File.Exists(paths.Ownership));
            var identity = await File.ReadAllBytesAsync(Path.Combine(paths.Data, "identity.key"));
            await recovery.StartAsync(executable, new HostOptions("0.7.0", executable, origin.Url, "none"), CancellationToken.None);
            Assert.Equal(identity, await File.ReadAllBytesAsync(Path.Combine(paths.Data, "identity.key")));
        }
        finally
        {
            if (!surviving.HasExited) { surviving.Kill(); }
            await Task.WhenAll(stdout, stderr);
        }
    }

    private static int OwnerPid(HostPaths paths)
    {
        using var document = JsonDocument.Parse(File.ReadAllText(paths.Ownership));
        return document.RootElement.GetProperty("Pid").GetInt32();
    }

    private static async Task Running(ManagedHostService service)
    {
        await Wait(() =>
        {
            Assert.True(service.Status.State != "error" && service.Status.State != "backoff", service.Status.Error);
            return service.Status.State == "running";
        });
    }

    private static async Task<JsonDocument> Status(ManagedHostService service)
    {
        JsonDocument? result = null;
        for (var index = 0; index < 100; index++)
        {
            var response = await service.SendAsync(HttpMethod.Get, "status", null, CancellationToken.None);
            Assert.Equal(200, response.StatusCode);
            var document = JsonDocument.Parse(response.Body);
            if (document.RootElement.GetProperty("addr").GetProperty("addrs").EnumerateArray().Any(item => item.TryGetProperty("Ip", out _)))
            {
                result = document;
                break;
            }

            document.Dispose();
            await Task.Delay(50);
        }

        return result ?? throw new Xunit.Sdk.XunitException("Native host did not publish its direct address.");
    }

    private static IPEndPoint Endpoint(JsonDocument status)
    {
        var ip = status.RootElement.GetProperty("addr").GetProperty("addrs").EnumerateArray().First(item => item.TryGetProperty("Ip", out _)).GetProperty("Ip").GetString()!;
        return new(IPAddress.Loopback, IPEndPoint.Parse(ip).Port);
    }

    private static string StableAddress(string invitation, int port)
    {
        var encoded = invitation["kausway://invite/".Length..].Replace('-', '+').Replace('_', '/');
        var node = JsonNode.Parse(Convert.FromBase64String(encoded.PadRight((encoded.Length + 3) / 4 * 4, '=')))!;
        node["addr"]!["addrs"] = JsonNode.Parse($"[{{\"Ip\":\"127.0.0.1:{port}\"}}]");
        return "kausway://invite/" + Convert.ToBase64String(Encoding.UTF8.GetBytes(node.ToJsonString())).TrimEnd('=').Replace('+', '-').Replace('/', '_');
    }

    private static async Task Fetch(string client, string directory)
    {
        var output = Path.Combine(directory, "range.bin");
        await Client(client, directory, "fetch", "/movie.bin", "--range", "bytes=4-13", "--output", output);
        Assert.Equal("456789abcd", await File.ReadAllTextAsync(output));
    }

    private static async Task Client(string executable, string directory, params string[] arguments)
    {
        var start = new ProcessStartInfo(executable) { UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true };
        foreach (var key in start.Environment.Keys.Where(key => key.StartsWith("KAUSWAY_", StringComparison.OrdinalIgnoreCase)).ToArray())
        {
            start.Environment.Remove(key);
        }

        foreach (var arg in new[] { "--data-dir", directory, "--relay-url", "none" }.Concat(arguments))
        {
            start.ArgumentList.Add(arg);
        }

        using var process = Process.Start(start)!;
        var stdout = process.StandardOutput.ReadToEndAsync();
        var stderr = process.StandardError.ReadToEndAsync();
        try
        {
            using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            await process.WaitForExitAsync(deadline.Token);
        }
        finally
        {
            if (!process.HasExited)
            {
                process.Kill(true);
            }
        }

        await Task.WhenAll(stdout, stderr);
        Assert.True(process.ExitCode == 0, "Native client operation failed (secret-bearing arguments/output intentionally omitted).");
    }

    private static async Task Wait(Func<bool> predicate)
    {
        for (var index = 0; index < 400; index++)
        {
            try
            {
                if (predicate()) { return; }
            }
            catch (Exception error) when (error is IOException or JsonException)
            {
            }

            await Task.Delay(100);
        }

        throw new Xunit.Sdk.XunitException("Managed host did not reach the expected lifecycle state.");
    }
}

internal sealed class AddressBridge : IAsyncDisposable
{
    private readonly UdpClient _socket = new(new IPEndPoint(IPAddress.Loopback, 0));
    private readonly CancellationTokenSource _stop = new();
    private readonly Task _worker;
    internal volatile IPEndPoint? Target;
    internal int Port => ((IPEndPoint)_socket.Client.LocalEndPoint!).Port;
    internal AddressBridge() => _worker = Task.Run(Forward);
    private async Task Forward()
    {
        IPEndPoint? client = null;
        try
        {
            while (!_stop.IsCancellationRequested)
            {
                var packet = await _socket.ReceiveAsync(_stop.Token);
                var target = Target;
                if (target is null) { continue; }
                if (packet.RemoteEndPoint.Equals(target))
                {
                    if (client is not null) { await _socket.SendAsync(packet.Buffer, client, _stop.Token); }
                }
                else
                {
                    client = packet.RemoteEndPoint;
                    await _socket.SendAsync(packet.Buffer, target, _stop.Token);
                }
            }
        }
        catch (OperationCanceledException) when (_stop.IsCancellationRequested) { }
    }

    public async ValueTask DisposeAsync()
    {
        _stop.Cancel();
        await _worker;
        _socket.Dispose();
        _stop.Dispose();
    }
}

internal sealed class RangeOrigin : IAsyncDisposable
{
    private readonly HttpListener _server = new();
    private readonly CancellationTokenSource _stop = new();
    private readonly Task _worker;
    internal string Url { get; }
    internal RangeOrigin()
    {
        using var reserve = new TcpListener(IPAddress.Loopback, 0);
        reserve.Start();
        var port = ((IPEndPoint)reserve.LocalEndpoint).Port;
        reserve.Stop();
        Url = $"http://127.0.0.1:{port}";
        _server.Prefixes.Add(Url + "/");
        _server.Start();
        _worker = Task.Run(async () =>
        {
            try
            {
                while (!_stop.IsCancellationRequested)
                {
                    var request = await _server.GetContextAsync().WaitAsync(_stop.Token);
                    var bytes = Encoding.UTF8.GetBytes(request.Request.Headers["Range"] == "bytes=4-13" ? "456789abcd" : "0123456789abcdefghijklmnopqrstuvwxyz");
                    request.Response.StatusCode = request.Request.Headers["Range"] is null ? 200 : 206;
                    request.Response.ContentLength64 = bytes.Length;
                    request.Response.Headers["Content-Range"] = "bytes 4-13/36";
                    await request.Response.OutputStream.WriteAsync(bytes, _stop.Token);
                    request.Response.Close();
                }
            }
            catch (OperationCanceledException) when (_stop.IsCancellationRequested) { }
        });
    }

    public async ValueTask DisposeAsync()
    {
        _stop.Cancel();
        await _worker;
        _server.Close();
        _stop.Dispose();
    }
}
