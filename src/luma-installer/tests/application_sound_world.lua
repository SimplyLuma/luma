-- SPDX-License-Identifier: Apache-2.0
--
-- application-sound.lua in a small world of PipeWire objects: what each kind
-- of connection sees, which recordings are stopped. WirePlumber's Lua API is
-- stood in for below, with 0.5.18's permission managers or without (0.5.14).
--
--   rpmlua application_sound_world.lua SCRIPT 0.5.18|0.5.14 ROW...
--
-- ROW is the stored microphone answer, before and after a change: no, yes or
-- "-" for none. Prints one "name value" line per fact.

-- rpmlua passes its arguments as "arg", counted from 1 after the script.
local first = arg [1]:find ("application_sound_world", 1, true) and 2 or 1
local SCRIPT, VERSION = arg [first], arg [first + 1]
local ANSWERS = { table.unpack (arg, first + 2) }
local APP = "org.example.Recorder"

Perm = { NONE = "-", R = "r", RX = "rx", RWX = "rwx", ALL = "all" }
Features, Feature = { ALL = 1 }, { Proxy = { BOUND = 1 } }
function Constraint (t) return t end
Interest, EventInterest = Constraint, Constraint
Log = { open_topic = function ()
  local quiet = function () end
  return { info = quiet, debug = quiet, warning = quiet, notice = quiet }
end }
Core = { timeout_add = function () end }

local function matches (object, interest)
  if interest.type ~= nil and interest.type ~= object.type then
    return false
  end
  for _, c in ipairs (interest) do
    local value = c.type == "gobject" and object [c [1]] or object.properties [c [1]]
    local found = false
    for i = 3, #c do
      found = found or (value ~= nil and tostring (value) == tostring (c [i]))
    end
    if found == (c [2] == "!") then
      return false
    end
  end
  return true
end

local world, managers = {}, {}

local function add (type, id, properties)
  local object = { type = type, ["bound-id"] = id, properties = properties, seen = {}, errors = 0 }
  function object:get_property (key) return self.properties [key] end
  function object:request_destroy () self.gone = true end
  function object:send_error () self.errors = self.errors + 1 end
  function object:update_permissions (permissions)
    for key, value in pairs (permissions) do self.seen [key] = value end
  end
  function object:attach_permission_manager (manager) self.manager = manager end
  table.insert (world, object)
  for _, om in ipairs (managers) do om:announce (object) end
  return object
end

function ObjectManager (interests)
  local om = { added = {} }
  local function wanted (object, filter)
    for _, interest in ipairs (interests) do
      if not object.gone and matches (object, interest) then
        return filter == nil or matches (object, filter)
      end
    end
    return false
  end
  function om:iterate (filter)
    local i = 0
    return function ()
      repeat i = i + 1 until world [i] == nil or wanted (world [i], filter)
      return world [i]
    end
  end
  function om:lookup (filter) return self:iterate (filter) () end
  function om:connect (signal, call)
    if signal == "object-added" then table.insert (self.added, call) end
  end
  function om:announce (object)
    if wanted (object) then
      for _, call in ipairs (self.added) do call (self, object) end
    end
  end
  function om:activate ()
    for object in self:iterate () do self:announce (object) end
    table.insert (managers, self)
  end
  return om
end

if VERSION ~= "0.5.14" then
  function PermissionManager ()
    local manager = { matched = {} }
    function manager:set_default_permissions (value) self.default = value end
    function manager:set_core_permissions () end
    function manager:add_interest_match (call, interest) table.insert (self.matched, { call, interest }) end
    function manager:add_interest_match_simple (value, interest)
      self:add_interest_match (function () return value end, interest)
    end
    function manager:connect () end
    function manager:activate () end
    function manager:update_permissions () end
    return manager
  end
end

-- What a client may do with an object. WirePlumber's own scripts come into
-- it where ours leaves a client to them.
local function view (client, object)
  local access = client.properties ["pipewire.access"]
  if client.manager ~= nil then
    local value = nil
    for _, m in ipairs (client.manager.matched) do
      if matches (object, m [2]) then
        local given = m [1] (client.manager, client, object)
        value = (value == nil or value == "-") and given or value
      end
    end
    return value or client.manager.default
  end
  if client.seen [object ["bound-id"]] ~= nil then
    return client.seen [object ["bound-id"]]
  end
  if access == "portal" then
    return VERSION == "0.5.14" and (object.properties ["media.role"] == "Camera" and "all" or "-") or "all"
  elseif access == "flatpak" and client.properties ["media.category"] ~= "Manager" then
    return "rx"
  end
  return client.seen ["any"] or "all"
end

local store = {}
local rows = {}
local function row (id)
  if id == "camera" then return { [APP] = { "yes" } } end
  return rows
end
Plugin = { find = function (name)
  if name == "portal-permissionstore" then
    return {
      call = function (_, _, _, id) return row (id) end,
      connect = function (_, _, call) store.changed = call end,
    }
  end
  return { call = function () end }
end }
function ImplMetadata ()
  return { activate = function () end, connect = function () end, set = function () end }
end
local hooks = {}
function SimpleEventHook (hook)
  return { register = function () table.insert (hooks, hook) end }
end
package.loaded ["linking-utils"] = { unwrap_select_target_event = function (_, event)
  return nil, nil, event.si, event.si.properties
end }

local function fire (kind, event)
  event.data = {}
  function event:get_subject () return self.subject end
  function event:get_data (key) return self.data [key] end
  function event:set_data (key, value) self.data [key] = value end
  function event:stop_processing () self.stopped = true end
  for _, hook in ipairs (hooks) do
    if hook.interests [1] [1] [3] == kind and not event.stopped then hook.execute (event) end
  end
  return event
end

-- The objects. ------------------------------------------------------------------

local clients = {
  portal = add ("client", 10, { ["pipewire.access"] = "portal", ["pipewire.access.portal.app_id"] = APP,
    ["pipewire.access.portal.media_roles"] = "Camera" }),
  share = add ("client", 11, { ["pipewire.access"] = "portal", ["pipewire.access.portal.app_id"] = APP,
    ["pipewire.access.portal.media_roles"] = "" }),
  unnamed = add ("client", 12, { ["pipewire.access"] = "portal" }),
  flatpak = add ("client", 13, { ["pipewire.access"] = "flatpak", ["pipewire.access.portal.app_id"] = APP }),
  manager = add ("client", 14, { ["pipewire.access"] = "flatpak", ["pipewire.access.portal.app_id"] = APP,
    ["media.category"] = "Manager" }),
  person = add ("client", 15, { ["pipewire.access"] = "unrestricted" }),
  host = add ("client", 16, { ["pipewire.access"] = "portal", ["pipewire.access.portal.app_id"] = "" }),
}
local objects = {
  microphone = add ("node", 30, { ["media.class"] = "Audio/Source", ["node.name"] = "mic" }),
  camera = add ("node", 31, { ["media.class"] = "Video/Source", ["media.role"] = "Camera", ["node.name"] = "cam" }),
  links = add ("factory", 32, { ["factory.name"] = "link-factory" }),
  streams = add ("factory", 33, { ["factory.name"] = "client-node" }),
  output = add ("node", 34, { ["media.class"] = "Audio/Sink", ["node.name"] = "out" }),
}
add ("node", 35, { ["media.class"] = "Audio/Source/Virtual/Capture", ["node.name"] = "shared", ["object.serial"] = "350",
  ["luma.audio-capture.app-id"] = APP })

rows = ANSWERS [1] ~= "-" and { [APP] = { ANSWERS [1] } } or {}
dofile (SCRIPT)
for _, client in pairs (clients) do
  client.manager = fire ("select-access", { subject = client }).data ["permission-manager"]
end
-- Each has a recording, a link it made itself from the microphone and one from
-- its own playback; then the sound shared with the application.
local streams = {}
for name, client in pairs (clients) do
  local id = client ["bound-id"]
  streams [name] = add ("node", id + 40, { ["media.class"] = "Stream/Input/Audio", ["client.id"] = tostring (id) })
  streams [name .. "-own-link"] = add ("link", id + 60, { ["client.id"] = tostring (id),
    ["link.output.node"] = "30", ["link.input.node"] = tostring (id + 40) })
  add ("node", id + 100, { ["media.class"] = "Stream/Output/Audio", ["client.id"] = tostring (id) })
  streams [name .. "-own-sound"] = add ("link", id + 80, { ["client.id"] = tostring (id),
    ["link.output.node"] = tostring (id + 100), ["link.input.node"] = "34" })
end
streams.shared = add ("node", 99, { ["media.class"] = "Stream/Input/Audio", ["client.id"] = "11", ["target.object"] = "350" })
streams.video = add ("node", 98, { ["media.class"] = "Stream/Input/Video", ["client.id"] = "10" })

if ANSWERS [2] ~= nil then
  rows = ANSWERS [2] ~= "-" and { [APP] = { ANSWERS [2] } } or {}
  store.changed (nil, "devices", "microphone", false, rows)
end

for name, client in pairs (clients) do
  for what, object in pairs (objects) do print ("sees." .. name .. "." .. what, view (client, object)) end
  print ("sees." .. name .. ".itself", view (client, client))
end
for name, stream in pairs (streams) do
  print ("open." .. name, not stream.gone)
  if stream.type == "node" and not stream.gone then
    local si = { properties = { ["item.node.direction"] = "input", ["media.type"] = name == "video" and "Video" or "Audio" } }
    function si:get_associated_proxy () return stream end
    print ("links." .. name, not fire ("select-target", { si = si }).stopped)
  end
end
