-- SPDX-License-Identifier: Apache-2.0
--
-- What an installed application may do with sound: play, and record only
-- when the person allowed it the microphone.
--
-- Installed as /usr/share/wireplumber/scripts/luma/application-sound.lua by
-- luma-application-installer and loaded by 70-luma-application-access.conf.
--
-- An application reaches PipeWire in one of three ways, and each is told
-- apart by what the server records, never by what the application says:
--
-- * its own PulseAudio server (luma-application-sound@.service), which
--   connects on pipewire-0-application-pulse and gives each of its clients
--   the access "luma-application" and the application's ID
--   (pipewire.access.portal.app_id), set by the server's own rules after
--   anything the application sent;
-- * the native socket for applications, pipewire-0-application
--   (60-luma-application-socket.conf): play only, no ID;
-- * a Flatpak on the session's sockets, which PipeWire and pipewire-pulse
--   mark with the access "flatpak" and its Flatpak ID.
--
-- The permission is the portal's own: the permission store's devices /
-- microphone row, ["yes"] for the application's ID. A change applies at
-- once: a grant makes the microphones visible and the next recording links;
-- a withdrawal hides them and ends any recording the application has open.
--
-- An application the person never answered (no row) is asked, never
-- refused in silence: it sees the microphones, and its first recording is
-- held unlinked while the "luma-application-asks" metadata (key: the
-- application's ID) asks luma-app-permissions to show the portal's access
-- dialog (app_media_ask.py), whose answer is stored in that row. The row
-- changing links the recording or refuses it. One held longer than ASK_WAIT
-- (nobody could be asked: no session, no portal) is refused, and so is one
-- whose ask was withdrawn without an answer.
--
-- A refused recording is told so (an access error on its stream, which
-- pipewire-pulse passes on as "Access denied") and is never left waiting.
-- The refusal is also written to the "luma-application-refusals" metadata
-- (key: the application's ID), which luma-app-permissions reads to offer the
-- person a way back from an earlier "no" (app_blocked.py). It carries the
-- time: PipeWire says nothing about a value set to what it already was.
--
-- WirePlumber 0.5.18 (the desktop's) applies the view with a permission
-- manager chosen in the select-access event; 0.5.14 (phones) has none, and
-- the permissions are set on each client as its own access-portal.lua does.

lutils = require ("linking-utils")
log = Log.open_topic ("s-luma-application")

NATIVE_SOCKET = "pipewire-0-application"
PULSE_SOCKET = "pipewire-0-application-pulse"
ACCESS = "luma-application"
SOURCES = {
  ["Audio/Source"] = true,
  ["Audio/Source/Virtual"] = true,
  ["Audio/Duplex"] = true,
}
-- Below libpulse's 30 s reply timeout, so the application gets the refusal
-- rather than a timeout.
ASK_WAIT = 25000

-- The application a client belongs to: (kind, app ID or nil), or nil for
-- a client that is not an installed application.
function identity (properties)
  local socket = properties ["pipewire.sec.socket"]
  local access = properties ["pipewire.access"]
  if socket == NATIVE_SOCKET then
    -- Anything on this socket may have named itself; it has no ID.
    return "native", nil
  end
  if socket == PULSE_SOCKET and access == ACCESS then
    local app = properties ["pipewire.access.portal.app_id"]
    return "pulse", (app ~= nil and app ~= "") and app or nil
  end
  if (access == "flatpak" or properties ["pipewire.sec.flatpak"] == "true")
      and properties ["media.category"] ~= "Manager" then
    -- A Flatpak with every device can open the sound card itself.
    local app = properties ["pipewire.access.portal.app_id"]
    return "flatpak", (app ~= nil and app ~= "") and app or nil
  end
  return nil
end

-- devices / microphone, kept current from the store's Changed signal.
pps = Plugin.find ("portal-permissionstore")
microphone = {}
microphone_loaded = false

function grants ()
  if not microphone_loaded and pps ~= nil then
    local found = pps:call ("lookup", "devices", "microphone")
    if found ~= nil then
      microphone = found
      microphone_loaded = true
    end
  end
  return microphone
end

-- "yes", "no", or nil when the person was never asked.
function answer (app)
  if app == nil then
    return "no"
  end
  local row = grants () [app]
  if row == nil then
    return nil
  end
  for _, value in pairs (row) do
    if value == "yes" then
      return "yes"
    end
  end
  for _, value in pairs (row) do
    if value == "no" then
      return "no"
    end
  end
  return nil
end

function allowed (app)
  return answer (app) == "yes"
end

-- Microphones are listed to an application that may record or may be asked.
function listed (app)
  return answer (app) ~= "no"
end

clients_om = ObjectManager { Interest { type = "client" } }
streams_om = ObjectManager {
  Interest { type = "node", Constraint { "media.class", "=", "Stream/Input/Audio" } },
}

-- An application client of its own server or of the application socket
-- (a Flatpak's view is WirePlumber's own; only its recordings are held to
-- the permission, below).
function viewed (client)
  local kind, app = identity (client.properties)
  return kind ~= nil and kind ~= "flatpak", kind, app
end

-- Its own streams, their ports and the links WirePlumber made for them:
-- pipewire-pulse names a stream and its sink by them and answers nothing
-- until it sees them.
nodes_om = ObjectManager { Interest { type = "node" } }

function owns (client, node_id)
  if node_id == nil then
    return false
  end
  local node = nodes_om:lookup {
    Constraint { "bound-id", "=", tonumber (node_id), type = "gobject" }
  }
  return node ~= nil and tonumber (node.properties ["client.id"]) == client ["bound-id"]
end

function kind_of (properties)
  if properties ["link.output.node"] ~= nil then
    return "link"
  elseif properties ["port.direction"] ~= nil then
    return "port"
  elseif properties ["node.name"] ~= nil or properties ["media.class"] ~= nil then
    return "node"
  end
  return nil
end

function own_object (client, object, kind)
  local properties = object.properties or {}
  if kind == "node" then
    return tonumber (properties ["client.id"]) == client ["bound-id"]
  elseif kind == "port" then
    return owns (client, properties ["node.id"])
  elseif kind == "link" then
    return owns (client, properties ["link.output.node"]) or owns (client, properties ["link.input.node"])
  end
  return false
end

if PermissionManager ~= nil then
  application_pm = PermissionManager ()
  application_pm:set_default_permissions (Perm.NONE)
  application_pm:set_core_permissions (Perm.RWX)
  -- Its own client: pipewire-pulse answers a client with that object's index,
  -- and libpulse drops a connection without one.
  application_pm:add_interest_match (function (_, client, object)
    return object ["bound-id"] == client ["bound-id"] and Perm.RX or Perm.NONE
  end, Interest { type = "client" })
  for _, kind in ipairs { "node", "port", "link" } do
    application_pm:add_interest_match (function (_, client, object)
      return own_object (client, object, kind) and Perm.RWX or Perm.NONE
    end, Interest { type = kind })
  end
  application_pm:add_interest_match_simple (Perm.RX, Interest {
    type = "factory", Constraint { "factory.name", "=", "client-node" } })
  application_pm:add_interest_match_simple (Perm.R, Interest {
    type = "metadata", Constraint { "metadata.name", "c", "default", "settings" } })
  application_pm:add_interest_match_simple (Perm.RX, Interest {
    type = "node", Constraint { "media.class", "=", "Audio/Sink" } })
  -- The graph's own drivers, which clock a stream when no device does.
  application_pm:add_interest_match_simple (Perm.RX, Interest {
    type = "node", Constraint { "factory.name", "=", "support.node.driver" } })
  application_pm:add_interest_match (function (_, client, _)
    local _, _, app = viewed (client)
    return listed (app) and Perm.RX or Perm.NONE
  end, Interest {
    type = "node", Constraint { "media.class", "c", "Audio/Source", "Audio/Source/Virtual", "Audio/Duplex" } })

  SimpleEventHook {
    name = "luma/application-sound/access",
    before = "client/find-config-access",
    interests = {
      EventInterest {
        Constraint { "event.type", "=", "select-access" },
      },
    },
    execute = function (event)
      local client = event:get_subject ()
      local application, kind, app = viewed (client)
      if not application then
        return
      end
      log:info (client, string.format ("application client (%s, %s): microphone %s",
          kind, tostring (app), allowed (app) and "allowed" or "not allowed"))
      event:set_data ("effective-access", ACCESS)
      event:set_data ("permission-manager", application_pm)
    end
  }:register ()

  application_pm:activate (Features.ALL, function (_, e)
    if e then
      log:warning ("failed to activate the application permission manager: " .. tostring (e))
    end
  end)

  function reapply ()
    application_pm:update_permissions ()
  end
else
  objects_om = ObjectManager {
    Interest { type = "node" },
    Interest { type = "port" },
    Interest { type = "link" },
    Interest { type = "factory" },
    Interest { type = "metadata" },
  }

  function object_permissions (object, app, client)
    local properties = object.properties or {}
    if own_object (client, object, kind_of (properties)) then
      return "rwx"
    end
    local class = properties ["media.class"]
    if class ~= nil then
      if class == "Audio/Sink" then
        return "rx"
      end
      if SOURCES [class] then
        return listed (app) and "rx" or "-"
      end
      return nil
    end
    if properties ["factory.name"] == "client-node" or properties ["factory.name"] == "support.node.driver" then
      return "rx"
    end
    local name = properties ["metadata.name"]
    if name == "default" or name == "settings" then
      return "r"
    end
    return nil
  end

  function apply (client)
    local application, kind, app = viewed (client)
    if not application then
      return
    end
    local permissions = { ["any"] = "-", [0] = "rwx", [client ["bound-id"]] = "rx" }
    for object in objects_om:iterate () do
      local value = object_permissions (object, app, client)
      if value ~= nil then
        permissions [object ["bound-id"]] = value
      end
    end
    client:update_permissions (permissions)
    log:info (client, string.format ("application client (%s, %s): microphone %s",
        kind, tostring (app), allowed (app) and "allowed" or "not allowed"))
  end

  clients_om:connect ("object-added", function (_, client)
    apply (client)
  end)

  objects_om:connect ("object-added", function (_, object)
    for client in clients_om:iterate () do
      local application, _, app = viewed (client)
      if application then
        local value = object_permissions (object, app, client)
        if value ~= nil then
          client:update_permissions { [object ["bound-id"]] = value }
        end
      end
    end
  end)

  function reapply ()
    for client in clients_om:iterate () do
      apply (client)
    end
  end

  objects_om:activate ()
end

function client_of (node)
  local id = node.properties ["client.id"]
  if id == nil then
    return nil
  end
  return clients_om:lookup {
    Constraint { "bound-id", "=", id, type = "gobject" }
  }
end

refusals = ImplMetadata ("luma-application-refusals")
refusals:activate (Features.ALL, function (_, e)
  if e then
    log:warning ("cannot create the luma-application-refusals metadata: " .. tostring (e))
  end
end)

function refuse (client, node, kind, app, why, message)
  message = message or "recording needs the microphone permission"
  log:info (client, string.format ("recording refused (%s, %s): %s (%s)", kind, tostring (app), message, why))
  client:send_error (node ["bound-id"], -13, message)
  if app ~= nil then
    refusals:set (0, app, "Spa:String:JSON",
        string.format ("{\"what\":\"microphone\",\"at\":%d}", os.time ()))
  end
end

-- Recordings held for an answer, by node id: { node, client, kind, app };
-- the applications being asked.
held = {}
asking = {}
asks = ImplMetadata ("luma-application-asks")
asks:activate (Features.ALL, function (_, e)
  if e then
    log:warning ("cannot create the luma-application-asks metadata: " .. tostring (e))
  end
end)

function rescan ()
  local source = Plugin.find ("standard-event-source")
  if source ~= nil then
    source:call ("schedule-rescan", "linking")
  end
end

function release (id, message, why)
  local entry = held [id]
  held [id] = nil
  if entry ~= nil and nodes_om:lookup {
      Constraint { "bound-id", "=", id, type = "gobject" } } ~= nil then
    refuse (entry.client, entry.node, entry.kind, entry.app, why, message)
  end
end

function hold (client, node, kind, app)
  local id = node ["bound-id"]
  local first = held [id] == nil
  held [id] = { node = node, client = client, kind = kind, app = app }
  if not first then
    return
  end
  log:info (client, string.format ("recording held (%s, %s): asking", kind, app))
  if not asking [app] then
    asking [app] = true
    asks:set (0, app, "Spa:String:JSON", "{\"what\":\"microphone\"}")
  end
  Core.timeout_add (ASK_WAIT, function ()
    if held [id] ~= nil and answer (app) == nil then
      release (id, "the microphone permission could not be asked", "no answer")
      -- The next recording asks again.
      if asking [app] then
        asking [app] = nil
        asks:set (0, app, nil, nil)
      end
    end
    return false
  end)
end

-- An ask withdrawn without an answer (the dialog could not be shown)
-- refuses what waited for it.
asks:connect ("changed", function (_, subject, key, _, value)
  if subject ~= 0 or key == nil or value ~= nil or not asking [key] then
    return
  end
  asking [key] = nil
  if answer (key) ~= nil then
    return
  end
  for id, entry in pairs (held) do
    if entry.app == key then
      release (id, "the microphone permission could not be asked", "ask withdrawn")
    end
  end
end)

-- An answer arrived: the held recordings are linked or refused by the
-- capture hook on the rescan, and the ask is cleared.
function answered ()
  for app, _ in pairs (asking) do
    if answer (app) ~= nil then
      asking [app] = nil
      asks:set (0, app, nil, nil)
    end
  end
  rescan ()
end

streams_om:connect ("object-removed", function (_, node)
  held [node ["bound-id"]] = nil
end)

-- A withdrawn grant ends the recordings already open. The stream node is
-- destroyed, not sent an error: pipewire-pulse tells its client a destroyed
-- stream was killed, and drops an errored one without a word.
function withdraw ()
  for node in streams_om:iterate () do
    local client = client_of (node)
    if client ~= nil then
      local kind, app = identity (client.properties)
      if kind ~= nil and not allowed (app) and held [node ["bound-id"]] == nil then
        log:info (client, string.format ("recording ended (%s, %s): permission withdrawn", kind, tostring (app)))
        node:request_destroy ()
      end
    end
  end
end

if pps ~= nil then
  pps:connect ("changed", function (_, table, id, deleted, permissions)
    if table ~= "devices" or id ~= "microphone" then
      return
    end
    microphone = (not deleted and permissions) or {}
    microphone_loaded = true
    reapply ()
    withdraw ()
    answered ()
  end)
else
  log:warning ("no permission store: applications may not record")
end

-- Every recording stream passes here before a source is chosen. A sound
-- output's monitor is a source too: recording what the computer plays needs
-- the same permission.
SimpleEventHook {
  name = "luma/application-sound/capture",
  before = "linking/find-defined-target",
  interests = {
    EventInterest {
      Constraint { "event.type", "=", "select-target" },
    },
  },
  execute = function (event)
    local _, _, si, si_props = lutils:unwrap_select_target_event (event)
    if si_props ["item.node.direction"] ~= "input" then
      return
    end
    local node = si:get_associated_proxy ("node")
    local client = node and client_of (node)
    if client == nil then
      return
    end
    local kind, app = identity (client.properties)
    local id = node ["bound-id"]
    if kind == nil or allowed (app) then
      if held [id] ~= nil then
        held [id] = nil
        log:info (client, string.format ("recording allowed (%s, %s)", kind, tostring (app)))
      end
      return
    end
    event:set_data ("target", nil)
    if app ~= nil and answer (app) == nil then
      hold (client, node, kind, app)
    else
      held [id] = nil
      refuse (client, node, kind, app, tostring (si_props ["node.name"]))
    end
    event:stop_processing ()
  end
}:register ()

nodes_om:activate ()
clients_om:activate ()
streams_om:activate ()
