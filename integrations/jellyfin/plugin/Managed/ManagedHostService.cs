using System;
using System.IO;
using System.Net.Http;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Plugin.Kausway.Configuration;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Net;
using MediaBrowser.Controller.Configuration;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Kausway.Managed;

/// <summary>Administrator-visible lifecycle state; contains no control token or invitation secrets.</summary>
public sealed record ManagedHostStatus(string State, string? Target, string? Version, string? Error, int Failures, string Storage);

/// <summary>Jellyfin-owned, opt-in supervisor. Failures are isolated from Jellyfin's own startup.</summary>
public sealed class ManagedHostService : BackgroundService
{
    private readonly HostPaths _paths;
    private readonly Func<PluginConfiguration> _configuration;
    private readonly Func<string> _defaultOrigin;
    private readonly HostInstaller _installer;
    private readonly Func<string, string?> _environment;
    private readonly ILogger<ManagedHostService>? _logger;
    private readonly SemaphoreSlim _changed = new(0, 1);
    private readonly object _operationLock = new();
    private CancellationTokenSource? _operation;
    private volatile ControlSettings? _connection;
    private volatile ManagedHostStatus _status;
    private int _revision;
    private volatile HostProcess? _activeChild;

    /// <summary>Resolves persistent paths from Jellyfin, not host OS or executable defaults.</summary>
    public ManagedHostService(IApplicationPaths paths, IServerConfigurationManager configuration, ILogger<ManagedHostService> logger)
        : this(new HostPaths(paths.ConfigurationDirectoryPath), () => Plugin.Instance?.Configuration ?? new PluginConfiguration(),
            () => DiscoverOrigin(configuration), new HostInstaller(), Environment.GetEnvironmentVariable)
    {
        _logger = logger;
        Plugin.ConfigurationSaved += NotifyConfigurationChanged;
    }

    internal ManagedHostService(HostPaths paths, Func<PluginConfiguration> configuration, Func<string> defaultOrigin,
        HostInstaller installer, Func<string, string?> environment)
    {
        _paths = paths;
        _configuration = configuration;
        _defaultOrigin = defaultOrigin;
        _installer = installer;
        _environment = environment;
        _status = new("external", null, null, null, 0, paths.Root);
    }

    /// <summary>Gets a secret-free snapshot; start/stop requests are handled by background work.</summary>
    public ManagedHostStatus Status => _status;

    /// <summary>Interrupts an in-flight install/start after configuration or desired state changes.</summary>
    public void NotifyConfigurationChanged()
    {
        Interlocked.Increment(ref _revision);
        lock (_operationLock)
        {
            _operation?.Cancel();
        }

        try
        {
            _changed.Release();
        }
        catch (SemaphoreFullException)
        {
        }
    }

    /// <summary>Validates managed settings before the dashboard saves them.</summary>
    public void Validate(PluginConfiguration configuration)
    {
        if (configuration.HostMode != "external" && configuration.HostMode != "managed")
        {
            throw new InvalidOperationException("Host mode must be external or managed.");
        }

        if (configuration.HostMode == "managed")
        {
            RejectExternalOverrides();
            _ = HostPlatform.Detect();
            _ = HostOptions.Read(configuration, _defaultOrigin);
        }
    }

    /// <summary>Forwards existing dashboard operations through the correct ownership mode.</summary>
    public Task<ControlResponse> SendAsync(HttpMethod method, string path, string? body, CancellationToken cancellationToken)
    {
        if (_configuration().HostMode == "managed")
        {
            var connection = _connection;
            return connection is null
                ? Task.FromResult(ControlResponse.Error(503, "managed_host_not_ready", _status.Error ?? "The managed host is not running yet."))
                : new ControlApiClient(connection, HostProcess.LocalHttp).SendAsync(method, path, body, cancellationToken);
        }

        var (settings, error) = ControlSettings.Resolve(_configuration(), _environment);
        return settings is null
            ? Task.FromResult(ControlResponse.Error(500, "bad_configuration", error ?? "Invalid external host settings."))
            : new ControlApiClient(settings).SendAsync(method, path, body, cancellationToken);
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var child = new HostProcess(_paths);
        _activeChild = child;
        FileStream? lease = null;
        HostOptions? running = null;
        var revision = Volatile.Read(ref _revision);
        var failures = 0;
        var retry = DateTimeOffset.MinValue;
        var recovered = false;
        var stableSince = DateTimeOffset.MaxValue;
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                CancellationTokenSource operation;
                lock (_operationLock)
                {
                    _operation = operation = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                }

                try
                {
                    var configuration = _configuration();
                    var managed = configuration.HostMode == "managed";
                    var currentRevision = Volatile.Read(ref _revision);
                    var reconcile = currentRevision != revision;
                    if (reconcile)
                    {
                        revision = currentRevision;
                        failures = 0;
                        retry = DateTimeOffset.MinValue;
                    }

                    if (managed && configuration.ManagedHostEnabled && (failures >= 5 || DateTimeOffset.UtcNow < retry))
                    {
                        await _changed.WaitAsync(TimeSpan.FromSeconds(1), stoppingToken).ConfigureAwait(false);
                        continue;
                    }

                    if ((managed && configuration.ManagedHostEnabled) || File.Exists(_paths.Ownership))
                    {
                        _paths.Ensure();
                        lease ??= new FileStream(Path.Combine(_paths.Root, "supervisor.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
                        if (!recovered)
                        {
                            SetState("recovering", null, null, null, failures);
                            await child.RecoverAsync(operation.Token).ConfigureAwait(false);
                            recovered = true;
                        }
                    }

                    if (!managed || !configuration.ManagedHostEnabled)
                    {
                        _connection = null;
                        await child.StopAsync().ConfigureAwait(false);
                        running = null;
                        failures = 0;
                        SetState(managed ? "stopped" : "external", null, null, null, 0);
                        lease?.Dispose();
                        lease = null;
                        recovered = false;
                    }
                    else if (failures < 5 && DateTimeOffset.UtcNow >= retry)
                    {
                        Validate(configuration);
                        var options = HostOptions.Read(configuration, _defaultOrigin);
                        var platform = HostPlatform.Detect();
                        if (running == options && child.Alive && failures > 0 && _status.Error is null &&
                            DateTimeOffset.UtcNow - stableSince >= TimeSpan.FromMinutes(2))
                        {
                            failures = 0;
                            SetState("running", platform.Target, child.Version, null, failures);
                        }

                        if (running is not null && !child.Alive)
                        {
                            _connection = null;
                            var exit = child.ExitCode;
                            await child.StopAsync().ConfigureAwait(false);
                            running = null;
                            throw new InvalidOperationException($"Managed host exited unexpectedly (exit {exit}).");
                        }

                        if (running is null || running != options || reconcile)
                        {
                            SetState("installing", platform.Target, child.Version, null, failures);
                            var executable = options.LocalExecutable.Length == 0
                                ? await _installer.InstallAsync(_paths, platform, options.Version, operation.Token).ConfigureAwait(false)
                                : options.LocalExecutable;
                            operation.Token.ThrowIfCancellationRequested();
                            _connection = null;
                            SetState("stopping", platform.Target, child.Version, null, failures);
                            running = null;
                            await child.StopAsync().ConfigureAwait(false);
                            SetState("starting", platform.Target, null, null, failures);
                            await child.StartAsync(executable, options, operation.Token).ConfigureAwait(false);
                            running = options;
                            stableSince = DateTimeOffset.UtcNow;
                            _connection = child.Connection;
                            SetState("running", platform.Target, child.Version, null, failures);
                        }
                    }
                }
                catch (OperationCanceledException) when (operation.IsCancellationRequested)
                {
                    // Reconcile the latest desired state; cancellation never launches a late child.
                }
                catch (Exception error) when (error is not OutOfMemoryException)
                {
                    var retained = running is not null && child.Alive;
                    if (!retained)
                    {
                        _connection = null;
                        try
                        {
                            await child.StopAsync().ConfigureAwait(false);
                        }
                        catch (Exception stopError) when (stopError is not OutOfMemoryException)
                        {
                            error = new InvalidOperationException(error.Message + " Host cleanup also failed: " + stopError.Message);
                        }

                        running = null;
                    }

                    failures++;
                    retry = DateTimeOffset.UtcNow.AddSeconds(Math.Min(30, Math.Pow(2, failures)));
                    SetState(retained ? "running" : failures >= 5 ? "error" : "backoff", _status.Target,
                        retained ? child.Version : null, retained ? "Requested change failed; the previous host is still running. " + error.Message : error.Message, failures);
                    _logger?.LogWarning("Kausway managed host is {State}: {Reason}", _status.State, error.Message);
                }
                finally
                {
                    lock (_operationLock)
                    {
                        _operation = null;
                        operation.Dispose();
                    }
                }

                await _changed.WaitAsync(TimeSpan.FromSeconds(1), stoppingToken).ConfigureAwait(false);
            }
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
        }
        finally
        {
            _connection = null;
            SetState("stopping", _status.Target, _status.Version, null, failures);
            try
            {
                await child.StopAsync().ConfigureAwait(false);
            }
            catch (Exception error) when (error is not OutOfMemoryException)
            {
                _logger?.LogWarning("Kausway owned-host shutdown failed: {Reason}", error.Message);
            }

            lease?.Dispose();
            _activeChild = null;
            SetState("stopped", null, null, null, failures);
        }
    }

    private void RejectExternalOverrides()
    {
        foreach (var name in new[] { ControlSettings.UrlVariable, ControlSettings.TokenVariable, ControlSettings.TokenFileVariable })
        {
            if (!string.IsNullOrWhiteSpace(_environment(name)))
            {
                throw new InvalidOperationException("External-host environment overrides are configured. Keep external mode for this deployment; remove its separate host supervisor before enabling managed mode.");
            }
        }
    }

    private void SetState(string state, string? target, string? version, string? error, int failures)
        => _status = new(state, target, version, error, failures, _paths.Root);

    private static string DiscoverOrigin(IServerConfigurationManager configuration)
    {
        var network = (NetworkConfiguration)configuration.GetConfiguration("network");
        if (!string.IsNullOrWhiteSpace(network.BaseUrl))
        {
            throw new InvalidOperationException("Automatic origin selection requires Jellyfin without a base URL. Supply a root HTTP proxy origin for a base-URL installation.");
        }

        if (network.InternalHttpPort <= 0 || network.InternalHttpPort > 65535)
        {
            throw new InvalidOperationException("Jellyfin has no usable internal HTTP port. Configure an explicit reachable HTTP origin.");
        }

        return $"http://127.0.0.1:{network.InternalHttpPort}";
    }

    /// <summary>Honors Jellyfin's shutdown deadline, including a proven-owned-process fallback.</summary>
    public override async Task StopAsync(CancellationToken cancellationToken)
    {
        using var deadline = cancellationToken.Register(() => _activeChild?.TerminateOwned());
        await base.StopAsync(cancellationToken).ConfigureAwait(false);
    }

    public override void Dispose()
    {
        Plugin.ConfigurationSaved -= NotifyConfigurationChanged;
        base.Dispose();
    }
}
