using System;
using System.Runtime.InteropServices;

namespace Jellyfin.Plugin.Kausway.Managed;

/// <summary>A supported native host release target, evaluated in Jellyfin's execution environment.</summary>
public sealed record HostPlatform(string Target, string Executable, string Extension)
{
    /// <summary>Detects the platform of this Jellyfin process, including inside containers.</summary>
    public static HostPlatform Detect()
        => Select(OperatingSystem.IsWindows() ? "windows" : OperatingSystem.IsMacOS() ? "macos" :
            OperatingSystem.IsLinux() ? "linux" : "unsupported", RuntimeInformation.ProcessArchitecture);

    /// <summary>Maps only tested target combinations; no implicit emulation fallback.</summary>
    public static HostPlatform Select(string os, Architecture architecture) => (os, architecture) switch
    {
        ("linux", Architecture.X64) => new("x86_64-unknown-linux-musl", "kausway-host", ".tar.gz"),
        ("linux", Architecture.Arm64) => new("aarch64-unknown-linux-musl", "kausway-host", ".tar.gz"),
        ("macos", Architecture.X64) => new("x86_64-apple-darwin", "kausway-host", ".tar.gz"),
        ("macos", Architecture.Arm64) => new("aarch64-apple-darwin", "kausway-host", ".tar.gz"),
        ("windows", Architecture.X64) => new("x86_64-pc-windows-msvc", "kausway-host.exe", ".zip"),
        _ => throw new InvalidOperationException($"No Kausway host is supplied for {os}/{architecture}."),
    };

    /// <summary>The immutable asset name in a Suite release.</summary>
    public string Asset(string version) => $"kausway-host-{version}-{Target}{Extension}";
}
