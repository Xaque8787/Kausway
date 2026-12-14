using Jellyfin.Plugin.Kausway.Managed;
using MediaBrowser.Controller;
using MediaBrowser.Controller.Plugins;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;

namespace Jellyfin.Plugin.Kausway;

/// <summary>Registers a single process owner with Jellyfin's application lifetime.</summary>
public sealed class ServiceRegistrator : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection serviceCollection, IServerApplicationHost applicationHost)
    {
        serviceCollection.AddSingleton<ManagedHostService>();
        serviceCollection.AddSingleton<IHostedService>(services => services.GetRequiredService<ManagedHostService>());
    }
}
