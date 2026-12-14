using System;
using System.Net.Http;
using System.Net.Mime;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using MediaBrowser.Common.Api;
using Jellyfin.Plugin.Kausway.Managed;
using Jellyfin.Plugin.Kausway.Configuration;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.Kausway.Api;

/// <summary>
/// Administrator-only relay from the dashboard page to kausway-host's control API. Only the listed
/// operations are forwarded, and the control token never leaves the server.
/// </summary>
[ApiController]
[Authorize(Policy = Policies.RequiresElevation)]
[Route("JellyfinKausway")]
[Produces(MediaTypeNames.Application.Json)]
public class KauswayController : ControllerBase
{
    private readonly ManagedHostService _managed;

    /// <summary>Uses the single Jellyfin-owned supervisor for managed mode.</summary>
    public KauswayController(ManagedHostService managed) => _managed = managed;

    /// <summary>Reports installation/lifecycle state without exposing control credentials.</summary>
    [HttpGet("Management")]
    public ActionResult GetManagement()
    {
        var configuration = Plugin.Instance?.Configuration ?? new PluginConfiguration();
        var status = _managed.Status;
        return Reply(new ControlResponse(200, JsonSerializer.Serialize(new
        {
            mode = configuration.HostMode,
            enabled = configuration.ManagedHostEnabled,
            state = status.State,
            target = status.Target,
            version = status.Version,
            error = status.Error,
            failures = status.Failures,
            storage = status.Storage,
        })));
    }

    /// <summary>Saves validated ownership/installation settings without exposing host credentials.</summary>
    [HttpPut("Management/Configuration")]
    public ActionResult ConfigureManagement([FromBody] PluginConfiguration configuration)
    {
        var plugin = Plugin.Instance;
        if (plugin is null)
        {
            return Reply(ControlResponse.Error(503, "plugin_not_ready", "The plugin is still loading."));
        }

        try
        {
            _managed.Validate(configuration);
        }
        catch (Exception error) when (error is InvalidOperationException or ArgumentException)
        {
            return Reply(ControlResponse.Error(400, "bad_configuration", error.Message));
        }

        plugin.UpdateConfiguration(configuration);
        return Reply(new ControlResponse(202, "{\"accepted\":true}"));
    }

    /// <summary>Changes the persisted desired state; execution happens in background work.</summary>
    [HttpPost("Management/{operation}")]
    public ActionResult Lifecycle([FromRoute] string operation)
    {
        var plugin = Plugin.Instance;
        if (plugin is null || plugin.Configuration.HostMode != "managed")
        {
            return Reply(ControlResponse.Error(409, "external_host", "Lifecycle controls require managed mode. External hosts remain owned by their supervisor."));
        }

        if (operation != "start" && operation != "stop" && operation != "restart")
        {
            return Reply(ControlResponse.Error(400, "bad_action", "Select start, stop or restart."));
        }

        try
        {
            if (operation != "stop")
            {
                _managed.Validate(plugin.Configuration);
            }
        }
        catch (InvalidOperationException error)
        {
            return Reply(ControlResponse.Error(400, "bad_configuration", error.Message));
        }

        lock (plugin.ConfigurationGate)
        {
            plugin.Configuration.ManagedHostEnabled = operation != "stop";
            plugin.SaveConfiguration();
            _managed.NotifyConfigurationChanged();
        }
        return Reply(new ControlResponse(202, "{\"accepted\":true}"));
    }

    /// <summary>Gets host status.</summary>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpGet("Status")]
    public Task<ActionResult> GetStatus(CancellationToken cancellationToken)
        => Forward(HttpMethod.Get, "status", null, cancellationToken);

    /// <summary>Gets connected sessions with their Kausway paths.</summary>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpGet("Sessions")]
    public Task<ActionResult> GetSessions(CancellationToken cancellationToken)
        => Forward(HttpMethod.Get, "sessions", null, cancellationToken);

    /// <summary>Gets paired devices.</summary>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpGet("Devices")]
    public Task<ActionResult> GetDevices(CancellationToken cancellationToken)
        => Forward(HttpMethod.Get, "devices", null, cancellationToken);

    /// <summary>Revokes a paired device.</summary>
    /// <param name="endpointId">The device's Kausway endpoint id.</param>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpDelete("Devices/{endpointId}")]
    public Task<ActionResult> RevokeDevice([FromRoute] string endpointId, CancellationToken cancellationToken)
        => Forward(HttpMethod.Delete, "devices/" + Uri.EscapeDataString(endpointId), null, cancellationToken);

    /// <summary>Gets pending invitations.</summary>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpGet("Invitations")]
    public Task<ActionResult> GetInvitations(CancellationToken cancellationToken)
        => Forward(HttpMethod.Get, "invitations", null, cancellationToken);

    /// <summary>Creates an invitation with its URL and an optional short code.</summary>
    /// <param name="body">JSON with label, optional ttl_secs and optional short_code.</param>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpPost("Invitations")]
    [Consumes(MediaTypeNames.Application.Json)]
    public Task<ActionResult> CreateInvitation([FromBody] JsonElement body, CancellationToken cancellationToken)
        => Forward(HttpMethod.Post, "invitations", body.GetRawText(), cancellationToken);

    /// <summary>Cancels a pending invitation.</summary>
    /// <param name="id">Invitation id.</param>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpDelete("Invitations/{id}")]
    public Task<ActionResult> CancelInvitation([FromRoute] string id, CancellationToken cancellationToken)
        => Forward(HttpMethod.Delete, "invitations/" + Uri.EscapeDataString(id), null, cancellationToken);

    /// <summary>Changes the transport policy.</summary>
    /// <param name="body">JSON with a policy field.</param>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpPut("Policy")]
    [Consumes(MediaTypeNames.Application.Json)]
    public Task<ActionResult> SetPolicy([FromBody] JsonElement body, CancellationToken cancellationToken)
        => Forward(HttpMethod.Put, "policy", body.GetRawText(), cancellationToken);

    /// <summary>Turns WebSocket forwarding on or off and chooses how the Origin header is sent.</summary>
    /// <param name="body">JSON with optional enabled and origin_header fields.</param>
    /// <param name="cancellationToken">Cancellation token.</param>
    /// <returns>The control API reply.</returns>
    [HttpPut("WebSocket")]
    [Consumes(MediaTypeNames.Application.Json)]
    public Task<ActionResult> SetWebSocket([FromBody] JsonElement body, CancellationToken cancellationToken)
        => Forward(HttpMethod.Put, "websocket", body.GetRawText(), cancellationToken);

    private async Task<ActionResult> Forward(
        HttpMethod method,
        string path,
        string? body,
        CancellationToken cancellationToken)
    {
        var plugin = Plugin.Instance;
        if (plugin is null)
        {
            return Reply(ControlResponse.Error(StatusCodes.Status503ServiceUnavailable, "plugin_not_ready", "The plugin is still loading."));
        }

        var reply = await _managed.SendAsync(method, path, body, cancellationToken).ConfigureAwait(false);
        if (reply.StatusCode == StatusCodes.Status401Unauthorized)
        {
            // Passing 401 through would make the web client treat the admin's own session as expired.
            reply = ControlResponse.Error(StatusCodes.Status502BadGateway, "host_rejected_token", "kausway-host rejected the control token. Check that the plugin reads the host's current token.");
        }

        return Reply(reply);
    }

    private ActionResult Reply(ControlResponse reply)
    {
        Response.Headers.CacheControl = "no-store";
        if (string.IsNullOrEmpty(reply.Body))
        {
            return new StatusCodeResult(reply.StatusCode);
        }

        return new ContentResult
        {
            StatusCode = reply.StatusCode,
            Content = reply.Body,
            ContentType = MediaTypeNames.Application.Json,
        };
    }
}
