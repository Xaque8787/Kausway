using System;
using System.IO;
using System.Text.RegularExpressions;
using Jellyfin.Plugin.Kausway.Configuration;

namespace Jellyfin.Plugin.Kausway.Managed;

/// <summary>Validated launch settings. This snapshot detects changes requiring a restart.</summary>
internal sealed record HostOptions(string Version, string LocalExecutable, string Origin, string Relay)
{
    internal static readonly Regex ReleaseVersion = new(@"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z]+([.-][0-9A-Za-z]+)*)?$", RegexOptions.CultureInvariant);

    internal static HostOptions Read(PluginConfiguration config, Func<string> defaultOrigin)
    {
        var version = config.ManagedHostVersion.Trim();
        if (!ReleaseVersion.IsMatch(version))
        {
            throw new InvalidOperationException("Select an explicit Suite release version, for example 0.7.0.");
        }

        var local = config.ManagedHostExecutable.Trim();
        if (local.Length != 0 && (!Path.IsPathFullyQualified(local) || !File.Exists(local)))
        {
            throw new InvalidOperationException("The supplied host executable must be an existing absolute file path.");
        }

        var origin = string.IsNullOrWhiteSpace(config.ManagedOrigin) ? defaultOrigin() : config.ManagedOrigin.Trim();
        if (!Uri.TryCreate(origin, UriKind.Absolute, out var uri) || uri.Scheme != Uri.UriSchemeHttp ||
            uri.AbsolutePath != "/" || uri.Query.Length != 0 || uri.Fragment.Length != 0 || uri.UserInfo.Length != 0)
        {
            throw new InvalidOperationException("The host origin must be a reachable http:// address without credentials, a base path, query, or fragment.");
        }

        var relay = config.ManagedRelayUrl.Trim();
        if (relay.Length != 0 && relay != "none" && (!Uri.TryCreate(relay, UriKind.Absolute, out var relayUri) ||
            (relayUri.Scheme != "https" && relayUri.Scheme != "http") || relayUri.UserInfo.Length != 0 || relayUri.Query.Length != 0 || relayUri.Fragment.Length != 0))
        {
            throw new InvalidOperationException("Relay must be empty, none, or an HTTP(S) relay URL without credentials.");
        }

        return new(version, local, uri.GetLeftPart(UriPartial.Authority), relay);
    }
}
