using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.Kausway.Configuration;

/// <summary>
/// Where to find kausway-host's control API. Environment variables override these values; see
/// <see cref="ControlSettings"/>.
/// </summary>
public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>Gets or sets the control API base URL, without the /v1 suffix.</summary>
    public string ControlUrl { get; set; } = ControlSettings.DefaultUrl;

    /// <summary>Gets or sets the path of the file holding the control API token.</summary>
    public string TokenFile { get; set; } = ControlSettings.DefaultTokenFile;

    /// <summary>Gets or sets external (existing behavior) or managed host ownership.</summary>
    public string HostMode { get; set; } = "external";

    /// <summary>Gets or sets whether the managed host should run, including after Jellyfin restarts.</summary>
    public bool ManagedHostEnabled { get; set; }

    /// <summary>Gets or sets the selected Suite version. Synchronization changes only the default for missing settings.</summary>
    public string ManagedHostVersion { get; set; } = "0.8.0";

    /// <summary>Gets or sets an optional absolute path to an administrator-supplied executable.</summary>
    public string ManagedHostExecutable { get; set; } = string.Empty;

    /// <summary>Gets or sets an optional HTTP origin override; empty discovers Jellyfin's internal listener.</summary>
    public string ManagedOrigin { get; set; } = string.Empty;

    /// <summary>Gets or sets the relay override; empty uses Iroh's default relays.</summary>
    public string ManagedRelayUrl { get; set; } = string.Empty;
}
