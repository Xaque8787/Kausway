using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Jellyfin.Plugin.Kausway.Configuration;
using Jellyfin.Plugin.Kausway.Managed;
using Xunit;

namespace Jellyfin.Plugin.Kausway.Tests;

public class ManagedHostFailureTests
{
    [Fact]
    public async Task DisableDuringDownloadCancelsInstallationWithoutLaunchingALateHost()
    {
        using var directory = new TestDirectory();
        using var handler = new InterruptedDownload();
        using var http = new HttpClient(handler);
        var config = new PluginConfiguration { HostMode = "managed", ManagedHostEnabled = true };
        var paths = new HostPaths(directory.Path);
        using var service = new ManagedHostService(paths, () => config, () => "http://127.0.0.1:8096", new HostInstaller(http), _ => null);
        try
        {
            await service.StartAsync(CancellationToken.None);
            await handler.Downloading.Task.WaitAsync(TimeSpan.FromSeconds(10));
            config.ManagedHostEnabled = false;
            service.NotifyConfigurationChanged();
            await Until(() => service.Status.State == "stopped");
            Assert.False(File.Exists(paths.Ownership));
            Assert.Empty(Directory.GetFiles(paths.Binaries, "*.download", SearchOption.AllDirectories));
            Assert.Empty(Directory.GetDirectories(paths.Binaries, ".install-*", SearchOption.AllDirectories));
            Assert.False(service.ExecuteTask!.IsCompleted);
        }
        finally
        {
            await service.StopAsync(CancellationToken.None);
        }
    }

    [Fact]
    public async Task InstallationFailureIsReportedWithoutFaultingTheJellyfinHostedService()
    {
        using var directory = new TestDirectory();
        using var handler = new FailedDownload();
        using var http = new HttpClient(handler);
        var config = new PluginConfiguration { HostMode = "managed", ManagedHostEnabled = true };
        using var service = new ManagedHostService(new HostPaths(directory.Path), () => config, () => "http://127.0.0.1:8096", new HostInstaller(http), _ => null);
        try
        {
            await service.StartAsync(CancellationToken.None);
            await Until(() => service.Status.State == "backoff");
            Assert.Equal(1, service.Status.Failures);
            Assert.NotNull(service.Status.Error);
            Assert.False(service.ExecuteTask!.IsCompleted);
            config.ManagedHostEnabled = false;
            service.NotifyConfigurationChanged();
            await Until(() => service.Status.State == "stopped");
        }
        finally
        {
            await service.StopAsync(CancellationToken.None);
        }
    }

    [Fact]
    public async Task OrphanRecoveryRejectsReusedPidAndNeverStopsUnrelatedProcess()
    {
        using var directory = new TestDirectory();
        var paths = new HostPaths(directory.Path);
        paths.Ensure();
        using var current = Process.GetCurrentProcess();
        HostPaths.AtomicPrivateWrite(paths.Ownership, JsonSerializer.Serialize(new
        {
            Pid = current.Id,
            StartedUtcTicks = current.StartTime.ToUniversalTime().Ticks + 1,
            Executable = current.MainModule!.FileName,
            EndpointId = (string?)null,
        }));
        await using var child = new HostProcess(paths);
        await Assert.ThrowsAsync<InvalidOperationException>(() => child.RecoverAsync(CancellationToken.None));
        Assert.False(current.HasExited);
        Assert.True(File.Exists(paths.Ownership));
    }

    private static async Task Until(Func<bool> check)
    {
        for (var index = 0; index < 100; index++)
        {
            if (check()) { return; }
            await Task.Delay(50);
        }

        throw new Xunit.Sdk.XunitException("Managed lifecycle did not reach the expected state.");
    }

    private sealed class InterruptedDownload : HttpMessageHandler
    {
        internal TaskCompletionSource Downloading { get; } = new(TaskCreationOptions.RunContinuationsAsynchronously);
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            if (request.RequestUri!.AbsolutePath.EndsWith(".sha256", StringComparison.Ordinal))
            {
                var asset = Path.GetFileName(request.RequestUri.AbsolutePath)[..^".sha256".Length];
                return new(HttpStatusCode.OK) { Content = new StringContent(new string('0', 64) + "  " + asset + "\n") };
            }

            Downloading.TrySetResult();
            await Task.Delay(Timeout.Infinite, cancellationToken);
            throw new InvalidOperationException("Canceled download unexpectedly resumed.");
        }
    }

    private sealed class FailedDownload : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
            => Task.FromResult(new HttpResponseMessage(HttpStatusCode.NotFound));
    }
}
