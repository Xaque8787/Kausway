using System;
using System.IO;
using System.Text;

namespace Jellyfin.Plugin.Kausway.Managed;

/// <summary>Plugin-owned persistent storage beneath Jellyfin's configuration directory.</summary>
public sealed class HostPaths
{
    /// <summary>Builds paths without using the executable directory or host OS defaults.</summary>
    public HostPaths(string jellyfinConfigurationDirectory)
    {
        Root = Path.Combine(Path.GetFullPath(jellyfinConfigurationDirectory), "kausway");
    }

    public string Root { get; }
    public string Data => Path.Combine(Root, "host-data");
    public string ConfigDirectory => Path.Combine(Root, "config");
    public string Configuration => Path.Combine(ConfigDirectory, "host.toml");
    public string Binaries => Path.Combine(Root, "binaries");
    public string Logs => Path.Combine(Root, "logs");
    internal string Ownership => Path.Combine(Root, "owned-host.json");
    internal string Address => Path.Combine(Data, "control-address.json");
    internal string Token => Path.Combine(Data, "control.token");

    /// <summary>Only restricts plugin-owned directories, never Jellyfin's parent configuration directory.</summary>
    public void Ensure()
    {
        foreach (var directory in new[] { Root, Data, ConfigDirectory, Binaries, Logs })
        {
            PrivateDirectory(directory);
        }

        if (!File.Exists(Configuration))
        {
            AtomicPrivateWrite(Configuration, "schema_version = 1\n");
        }
    }

    internal static void PrivateDirectory(string path)
    {
        Directory.CreateDirectory(path);
        if (!OperatingSystem.IsWindows())
        {
            File.SetUnixFileMode(path, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        }
    }

    internal static void AtomicPrivateWrite(string path, string contents)
    {
        var temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write, Share = FileShare.None };
            if (!OperatingSystem.IsWindows())
            {
                options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
            }

            using (var stream = new FileStream(temporary, options))
            {
                var bytes = Encoding.UTF8.GetBytes(contents);
                stream.Write(bytes);
                stream.Flush(true);
            }

            File.Move(temporary, path, true);
        }
        finally
        {
            File.Delete(temporary);
        }
    }
}
