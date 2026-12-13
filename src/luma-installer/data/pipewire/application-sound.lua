-- SPDX-License-Identifier: Apache-2.0
--
-- What an installed application may do with sound: play, and record unless
-- the person took the microphone away from it.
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
-- microphone row for the application's ID. ["no"] refuses; an application
-- without a row, or with any other answer, records at its first try and is
-- never asked about (ADR-052, Amendment 4). A change applies at once: a "no"
-- hides the microphones and ends any recording the application has open.
--
-- Who records and who films is written to the "luma-application-uses"
-- metadata (key: the application's ID, value: {"microphone":true,
-- "camera":true}). luma-app-permissions reads it: it stores the first
-- recording in the row, so Settings lists it, and it names the application
-- beside the indicator in the bar (app_in_use.py). A camera reaches an
-- application through the portal, whose connection carries its ID.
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

-- devices / camera, the same way. The portal stores "yes" before it connects
-- an application, so one without a row has not come through it.
camera = nil

function films_allowed (app)
  camera = camera or pps:call ("lookup", "devices", "camera")
  for _, value in pairs (camera and camera [app] or {}) do
    if value == "yes" then
      return true
    end
  end
  return false
end

-- "yes", "no", or nil when nothing was stored yet. A recorder Luma cannot
-- name, and any recorder while there is no permission store, counts as "no":
-- a person's "no" could not be applied to it.
function answer (app)
  if app == nil or pps == nil then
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
  return answer (app) ~= "no"
end

-- Microphones are listed to an application that may record.
function listed (app)
  return allowed (app)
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

  -- The camera portal's connections. WirePlumber 0.5.18 decides for them too
  -- (find-portal-access.lua), but takes a change of any "devices" row for the
  -- camera's: after one application's microphone row changed, an allowed
  -- application was told "target not found" and a refused one could film.
  -- The decision is the same here, from the camera's own rows.
  camera_pm = PermissionManager ()
  camera_pm:set_default_permissions (Perm.ALL)
  camera_pm:add_interest_match (function (_, client, _)
    return films_allowed (client.properties ["pipewire.access.portal.app_id"]) and Perm.ALL or Perm.NONE
  end, Interest {
    type = "node",
    Constraint { "media.role", "=", "Camera" },
    Constraint { "media.class", "=", "Video/Source" },
  })
  -- PipeWire holds such a connection back until it has its permissions.
  camera_pm:connect ("client-properties-changed", function (_, client)
    if client:get_property ("pipewire.access.portal.gated") == "true" then
      client:update_permissions { [0] = "all" }
    end
  end)

  SimpleEventHook {
    name = "luma/application-sound/camera",
    before = "client/find-portal-access",
    interests = {
      EventInterest {
        Constraint { "event.type", "=", "select-access" },
      },
    },
    execute = function (event)
      local properties = event:get_subject ().properties
      local app = properties ["pipewire.access.portal.app_id"]
      if properties ["pipewire.access"] == "portal" and properties ["pipewire.access.portal.is_portal"] ~= "yes"
          and app ~= nil and app ~= "" and pps ~= nil
          and tostring (properties ["pipewire.access.portal.media_roles"]):find ("Camera", 1, true)
          and event:get_data ("permission-manager") == nil then
        event:set_data ("permission-manager", camera_pm)
      end
    end
  }:register ()

  camera_pm:activate (Features.ALL, function (_, e)
    if e then
      log:warning ("failed to activate the camera permission manager: " .. tostring (e))
    end
  end)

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

function refuse (client, node, kind, app, why)
  local message = "the microphone is switched off for this application"
  log:info (client, string.format ("recording refused (%s, %s): %s (%s)", kind, tostring (app), message, why))
  client:send_error (node ["bound-id"], -13, message)
  if app ~= nil then
    refusals:set (0, app, "Spa:String:JSON",
        string.format ("{\"what\":\"microphone\",\"at\":%d}", os.time ()))
  end
end

-- What each application has open now: in_use [app] [kind] [node id] = true.
in_use = {}
uses = ImplMetadata ("luma-application-uses")
uses:activate (Features.ALL, function (_, e)
  if e then
    log:warning ("cannot create the luma-application-uses metadata: " .. tostring (e))
  end
end)

function set_use (app, kind, id, on)
  if app == nil then
    return
  end
  local kinds = in_use [app] or { microphone = {}, camera = {} }
  in_use [app] = kinds
  if (kinds [kind] [id] or false) == on then
    return
  end
  local before = next (kinds [kind]) ~= nil
  kinds [kind] [id] = on or nil
  if before == (next (kinds [kind]) ~= nil) then
    return
  end
  local open = {}
  for _, name in ipairs { "camera", "microphone" } do
    if next (kinds [name]) ~= nil then
      table.insert (open, string.format ("\"%s\":true", name))
    end
  end
  -- An ended use is written as {}, not removed: a reader sees every change.
  uses:set (0, app, "Spa:String:JSON", "{" .. table.concat (open, ",") .. "}")
end

-- The node is gone: so is every use of it.
function forget_node (id)
  for app, kinds in pairs (in_use) do
    for kind, _ in pairs (kinds) do
      set_use (app, kind, id, false)
    end
  end
end

-- Records: while the stream runs, not while an application only keeps one.
function records (node, state)
  local client = client_of (node)
  if client ~= nil then
    local _, app = identity (client.properties)
    set_use (app, "microphone", node ["bound-id"], state == "running")
  end
end

streams_om:connect ("object-added", function (_, node)
  records (node, node.state)
  node:connect ("state-changed", function (changed, _, state)
    records (changed, state)
  end)
end)
streams_om:connect ("object-removed", function (_, node)
  forget_node (node ["bound-id"])
end)

-- Films from the camera portal: its connections carry the application's ID
-- and the role Camera, set by the portal; a screen share's do not.
films_om = ObjectManager {
  Interest { type = "node", Constraint { "media.class", "=", "Stream/Input/Video" } },
}

-- (whether the connection is the camera portal's, the application's ID or nil)
function filmer (node)
  local client = client_of (node)
  local properties = client ~= nil and client.properties or {}
  local app = properties ["pipewire.access.portal.app_id"]
  return tostring (properties ["pipewire.access.portal.media_roles"]):find ("Camera", 1, true) ~= nil,
      app ~= "" and app or nil
end

function films (node, state)
  local films_now, app = filmer (node)
  if films_now then
    set_use (app, "camera", node ["bound-id"], state == "running")
  end
end

films_om:connect ("object-added", function (_, node)
  films (node, node.state)
  node:connect ("state-changed", function (changed, _, state)
    films (changed, state)
  end)
end)
films_om:connect ("object-removed", function (_, node)
  forget_node (node ["bound-id"])
end)

-- A withdrawn grant ends the recordings already open. The stream node is
-- destroyed, not sent an error: pipewire-pulse tells its client a destroyed
-- stream was killed, and drops an errored one without a word.
function withdraw ()
  for node in streams_om:iterate () do
    local client = client_of (node)
    if client ~= nil then
      local kind, app = identity (client.properties)
      if kind ~= nil and not allowed (app) then
        log:info (client, string.format ("recording ended (%s, %s): permission withdrawn", kind, tostring (app)))
        node:request_destroy ()
      end
    end
  end
end

if pps ~= nil then
  pps:connect ("changed", function (_, table, id, deleted, permissions)
    if table ~= "devices" then
      return
    end
    if id == "camera" then
      camera = (not deleted and permissions) or {}
      if camera_pm ~= nil then
        camera_pm:update_permissions ()
      end
      for node in films_om:iterate () do
        local films_now, app = filmer (node)
        if films_now and app ~= nil and not films_allowed (app) then
          node:request_destroy ()
        end
      end
    end
    if id ~= "microphone" then
      return
    end
    microphone = (not deleted and permissions) or {}
    microphone_loaded = true
    reapply ()
    withdraw ()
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
    if kind == nil then
      return
    end
    if allowed (app) then
      return
    end
    event:set_data ("target", nil)
    refuse (client, node, kind, app, tostring (si_props ["node.name"]))
    event:stop_processing ()
  end
}:register ()

nodes_om:activate ()
clients_om:activate ()
streams_om:activate ()
films_om:activate ()
