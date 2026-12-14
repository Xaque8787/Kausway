using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace Jellyfin.Plugin.Kausway.Managed;

/// <summary>Owns exactly one host process and authenticates its local control listener.</summary>
internal sealed class HostProcess : IAsyncDisposable
{
    internal static readonly HttpClient LocalHttp = new(new SocketsHttpHandler { UseProxy = false, AllowAutoRedirect = false })
    {
        Timeout = TimeSpan.FromSeconds(3),
    };

    private readonly HostPaths _paths;
    private Process? _process;
    private Task _output = Task.CompletedTask;
    private Task _error = Task.CompletedTask;
    private readonly object _logLock = new();
    private sealed record Ownership(int Pid, long StartedUtcTicks, string Executable, string? EndpointId);
    private Ownership? _ownership;

    internal HostProcess(HostPaths paths) => _paths = paths;
    internal ControlSettings? Connection { get; private set; }
    internal string? Version { get; private set; }
    internal bool Alive => _process is not null && !_process.HasExited;
    internal int? ExitCode => _process is not null && _process.HasExited ? _process.ExitCode : null;

    internal async Task RecoverAsync(CancellationToken cancellationToken)
    {
        if (!File.Exists(_paths.Ownership))
        {
            return;
        }

        var owner = JsonSerializer.Deserialize<Ownership>(await File.ReadAllTextAsync(_paths.Ownership, cancellationToken).ConfigureAwait(false))
            ?? throw new InvalidDataException("Invalid managed-host ownership record.");
        Process process;
        try
        {
            process = Process.GetProcessById(owner.Pid);
        }
        catch (ArgumentException)
        {
            File.Delete(_paths.Ownership);
            return;
        }

        if (process.HasExited)
        {
            process.Dispose();
            File.Delete(_paths.Ownership);
            return;
        }

        // Never kill by a bare PID read from disk: PIDs are reused after exit.
        if (process.StartTime.ToUniversalTime().Ticks != owner.StartedUtcTicks ||
            !SamePath(process.MainModule?.FileName, owner.Executable))
        {
            process.Dispose();
            throw new InvalidOperationException("The saved host ownership record no longer matches its process. No process was stopped; inspect the stale ownership record.");
        }

        _process = process;
        _ownership = owner;
        try
        {
            await WaitReadyAsync(null, owner.EndpointId, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex) when (ex is IOException or HttpRequestException or InvalidOperationException or JsonException or TimeoutException)
        {
            // Exact process start-time and executable ownership were proven above;
            // a broken listener must not prevent cleanup of this installation's orphan.
        }

        await StopAsync().ConfigureAwait(false);
    }

    internal async Task StartAsync(string executable, HostOptions options, CancellationToken cancellationToken)
    {
        if (_process is not null)
        {
            throw new InvalidOperationException("Stop the previous managed host before starting another.");
        }

        _paths.Ensure();
        File.Delete(_paths.Address);
        var start = new ProcessStartInfo(executable)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            RedirectStandardInput = true,
            WorkingDirectory = _paths.Root,
        };
        foreach (var key in new System.Collections.Generic.List<string>(start.Environment.Keys))
        {
            if (key.StartsWith("KAUSWAY_", StringComparison.OrdinalIgnoreCase) || key.StartsWith("JELLYFIN_KAUSWAY_", StringComparison.OrdinalIgnoreCase))
            {
                start.Environment.Remove(key);
            }
        }

        // Fixed informational filtering prevents inherited debug filters exposing request details.
        start.Environment["RUST_LOG"] = "kausway_host=info,kausway_transport=warn,iroh=warn,noq=warn";
        foreach (var arg in new[] { "serve", "--config", _paths.Configuration, "--data-dir", _paths.Data,
                     "--origin", options.Origin, "--control-listen", "127.0.0.1:0" })
        {
            start.ArgumentList.Add(arg);
        }

        if (options.Relay.Length != 0)
        {
            start.ArgumentList.Add("--relay-url");
            start.ArgumentList.Add(options.Relay);
        }

        cancellationToken.ThrowIfCancellationRequested();
        var process = Process.Start(start) ?? throw new InvalidOperationException("Could not start the managed host.");
        _process = process;
        process.StandardInput.Close();
        _output = CaptureAsync(process.StandardOutput);
        _error = CaptureAsync(process.StandardError);
        _ownership = new(process.Id, process.StartTime.ToUniversalTime().Ticks,
            Path.GetFullPath(executable), null);
        WriteOwnership();
        try
        {
            await WaitReadyAsync(options.LocalExecutable.Length == 0 ? options.Version : null, null, cancellationToken).ConfigureAwait(false);
            // Query modules only after readiness: Windows may not have initialized them
            // immediately after CreateProcess returns. Keep an initial ownership record meanwhile.
            try
            {
                _ownership = _ownership! with { Executable = process.MainModule?.FileName ?? Path.GetFullPath(executable) };
            }
            catch (System.ComponentModel.Win32Exception)
            {
                // Recovery will remain conservative if the OS disallows module inspection.
            }

            WriteOwnership();
        }
        catch
        {
            await StopAsync().ConfigureAwait(false);
            throw;
        }
    }

    private void WriteOwnership() => HostPaths.AtomicPrivateWrite(_paths.Ownership, JsonSerializer.Serialize(_ownership));

    private async Task WaitReadyAsync(string? expectedVersion, string? expectedId, CancellationToken cancellationToken)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(TimeSpan.FromSeconds(30));
        try
        {
            while (true)
            {
                timeout.Token.ThrowIfCancellationRequested();
                if (!Alive)
                {
                    throw new InvalidOperationException($"Managed host exited during startup (exit {ExitCode}). Check its log and OS execution permissions.");
                }

                try
                {
                    if (File.Exists(_paths.Address) && File.Exists(_paths.Token))
                    {
                        using var file = JsonDocument.Parse(await File.ReadAllTextAsync(_paths.Address, timeout.Token).ConfigureAwait(false));
                        var listen = file.RootElement.GetProperty("listen").GetString();
                        if (listen is null || !IPEndPoint.TryParse(listen, out var address) || !address.Address.Equals(IPAddress.Loopback) || address.Port == 0)
                        {
                            throw new InvalidDataException("The managed host did not publish an allocated IPv4 loopback control listener.");
                        }

                        var settings = new ControlSettings(new Uri($"http://127.0.0.1:{address.Port}"), null, _paths.Token);
                        var reply = await new ControlApiClient(settings, LocalHttp).SendAsync(HttpMethod.Get, "status", null, timeout.Token).ConfigureAwait(false);
                        if (reply.StatusCode == 200)
                        {
                            using var status = JsonDocument.Parse(reply.Body);
                            var body = status.RootElement;
                            var version = body.GetProperty("host_version").GetString();
                            var endpoint = body.GetProperty("endpoint_id").GetString();
                            var shutdown = false;
                            var dynamicAddress = false;
                            foreach (var capability in body.GetProperty("capabilities").EnumerateArray())
                            {
                                shutdown |= capability.GetString() == "shutdown";
                                dynamicAddress |= capability.GetString() == "dynamic_control_address";
                            }

                            if (body.GetProperty("control_api").GetInt32() != 1 || !body.GetProperty("ready").GetBoolean() ||
                                !shutdown || !dynamicAddress || endpoint is null || !Regex.IsMatch(endpoint, "^[0-9a-f]{64}$") ||
                                (expectedVersion is not null && version != expectedVersion) || (expectedId is not null && endpoint != expectedId))
                            {
                                throw new InvalidOperationException("Managed host version, identity, readiness or control capabilities do not match this installation.");
                            }

                            Connection = settings;
                            Version = version;
                            _ownership = _ownership! with { EndpointId = endpoint };
                            return;
                        }
                    }
                }
                catch (Exception ex) when (ex is IOException or JsonException or HttpRequestException)
                {
                    // The process may be atomically replacing runtime files or binding its listener.
                }

                await Task.Delay(100, timeout.Token).ConfigureAwait(false);
            }
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            throw new TimeoutException("Managed host did not become ready within 30 seconds. Check its log and execution permissions.");
        }
    }

    internal async Task StopAsync()
    {
        var process = _process;
        if (process is null)
        {
            return;
        }

        try
        {
            if (!process.HasExited)
            {
                if (Connection is not null)
                {
                    using var grace = new CancellationTokenSource(TimeSpan.FromSeconds(15));
                    try
                    {
                        await new ControlApiClient(Connection, LocalHttp).SendAsync(HttpMethod.Post, "shutdown", "{}", grace.Token).ConfigureAwait(false);
                        await process.WaitForExitAsync(grace.Token).ConfigureAwait(false);
                    }
                    catch (Exception ex) when (ex is OperationCanceledException or HttpRequestException or IOException)
                    {
                        // Only this proven-owned process is eligible for the bounded fallback.
                    }
                }

                if (!process.HasExited)
                {
                    Log("Graceful shutdown did not complete; terminating the owned host process.");
                    process.Kill();
                    using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(5));
                    await process.WaitForExitAsync(deadline.Token).ConfigureAwait(false);
                }
            }

            try
            {
                await Task.WhenAll(_output, _error).WaitAsync(TimeSpan.FromSeconds(2)).ConfigureAwait(false);
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or TimeoutException)
            {
                // Log I/O cannot prevent cleanup of a host that has already exited.
            }
            File.Delete(_paths.Ownership);
        }
        finally
        {
            Connection = null;
            Version = null;
            if (process.HasExited)
            {
                process.Dispose();
                _process = null;
                _ownership = null;
                _output = _error = Task.CompletedTask;
            }
        }
    }

    internal void TerminateOwned()
    {
        try
        {
            var process = _process;
            if (process is not null && !process.HasExited)
            {
                process.Kill();
            }
        }
        catch (Exception error) when (error is InvalidOperationException or System.ComponentModel.Win32Exception)
        {
            // An exit/dispose can race the application's final shutdown deadline.
        }
    }

    private async Task CaptureAsync(StreamReader reader)
    {
        try
        {
            while (await reader.ReadLineAsync().ConfigureAwait(false) is { } line)
            {
                Log(line);
            }
        }
        catch (Exception ex) when (ex is IOException or ObjectDisposedException)
        {
        }
    }

    private void Log(string line)
    {
        // Do not retain secret-bearing lines even if a supplied executable logs them.
        if (line.Contains("://invite/", StringComparison.OrdinalIgnoreCase) ||
            line.Contains("Bearer ", StringComparison.OrdinalIgnoreCase) ||
            line.Contains("short_code", StringComparison.OrdinalIgnoreCase) ||
            Regex.IsMatch(line, @"\bK1[-:][A-Za-z0-9-]+"))
        {
            line = "[secret-bearing host output omitted]";
        }

        if (line.Length > 8192)
        {
            line = line[..8192];
        }

        lock (_logLock)
        {
            var path = Path.Combine(_paths.Logs, "host.log");
            if (File.Exists(path) && new FileInfo(path).Length > 1024 * 1024)
            {
                File.Move(path, path + ".1", true);
            }

            // Restrict at creation, including rotated logs. Windows inherits the private parent ACL.
            if (!File.Exists(path))
            {
                HostPaths.AtomicPrivateWrite(path, string.Empty);
            }

            File.AppendAllText(path, DateTimeOffset.UtcNow.ToString("O") + " " + line + Environment.NewLine);
        }
    }

    private static bool SamePath(string? left, string right) => left is not null &&
        string.Equals(Path.GetFullPath(left), Path.GetFullPath(right), OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal);

    public async ValueTask DisposeAsync() => await StopAsync().ConfigureAwait(false);
}
