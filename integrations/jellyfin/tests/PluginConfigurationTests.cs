using System.IO;
using System.Reflection;
using System.Xml.Serialization;
using Jellyfin.Plugin.Kausway.Configuration;
using Xunit;

namespace Jellyfin.Plugin.Kausway.Tests;

public class PluginConfigurationTests
{
    [Theory]
    [InlineData(null)]
    [InlineData("0.7.0")]
    [InlineData("0.5.1")]
    public void OnlyMissingSettingsUseTheCompiledSuiteVersion(string? saved)
    {
        var version = typeof(Plugin).Assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()!
            .InformationalVersion.Split('+')[0];
        Assert.Equal(version, new PluginConfiguration().ManagedHostVersion);
        var element = saved is null ? "" : $"<ManagedHostVersion>{saved}</ManagedHostVersion>";
        var serializer = new XmlSerializer(typeof(PluginConfiguration));
        using var xml = new StringReader($"<PluginConfiguration>{element}</PluginConfiguration>");
        var settings = Assert.IsType<PluginConfiguration>(serializer.Deserialize(xml));
        Assert.Equal(saved ?? version, settings.ManagedHostVersion);
        Assert.Equal("external", settings.HostMode);
    }
}
