/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-context.h"
#include <gio/gio.h>
#include "luma-context-private.h"
#include "luma-ui-kit.h"

/* What one source says about the session; NULL / -1 is "does not say". */
typedef struct {
  const char *presentation; /* desktop, tablet or mobile (interned) */
  const char *posture;      /* the effective posture; "tv" matters (interned) */
  int touch;
  GStrv desktop_outputs;    /* connectors of Desktop displays in a Tablet session */
} SessionFacts;

struct _LumaContext {
  GObject parent_instance;
  LumaPresentationMode presentation;
  LumaInputMode input;
  GDBusProxy *session;
  GDBusProxy *portal;
  const char *experience;
  gboolean tv;
  gboolean tv_forced; /* LUMA_POSTURE decides; the bus does not override it */
  /* Sources in order (ADR-058): the Settings portal's
   * org.projectluma.presentation namespace, which sandboxed apps can read
   * without a talk-name; then ShellState1, for host apps where the portal is
   * missing; then what the context was built with. */
  SessionFacts from_portal;
  SessionFacts from_shell;
  LumaPresentationMode base_presentation;
  const char *base_experience;
  LumaInputMode base_input;
  gboolean base_tv;
  int status_height;
  int gesture_height;
  gboolean client_fullscreen;
  int session_status_height;
  int session_gesture_height;
  /* The displays the window drawn from this context is on; NULL before its
   * first frame. A window on a Desktop display is a Desktop window. */
  GStrv outputs;
  gboolean opening_windowed;
  gboolean beside_desktop;
};
G_DEFINE_FINAL_TYPE(LumaContext, luma_context, G_TYPE_OBJECT)
G_DEFINE_ENUM_TYPE(LumaPresentationMode, luma_presentation_mode,
                   G_DEFINE_ENUM_VALUE(LUMA_PRESENTATION_WINDOWED, "windowed"),
                   G_DEFINE_ENUM_VALUE(LUMA_PRESENTATION_FULLSCREEN_MOBILE,
                                       "fullscreen-mobile"))
G_DEFINE_ENUM_TYPE(LumaInputMode, luma_input_mode,
                   G_DEFINE_ENUM_VALUE(LUMA_INPUT_POINTER, "pointer"),
                   G_DEFINE_ENUM_VALUE(LUMA_INPUT_TOUCH, "touch"))
enum { PROP_0, PROP_PRESENTATION, PROP_INPUT, PROP_EXPERIENCE, PROP_TV,
       PROP_STATUS_HEIGHT, PROP_GESTURE_HEIGHT, PROP_CLIENT_FULLSCREEN, N_PROPS };
static GParamSpec *properties[N_PROPS];

#define PRESENTATION_NAMESPACE "org.projectluma.presentation"

static const char *known_presentation(const char *value) {
  if (value && (g_str_equal(value, "desktop") || g_str_equal(value, "tablet") ||
                g_str_equal(value, "mobile")))
    return g_intern_string(value);
  return NULL;
}

static void set_int(LumaContext *self, int *field, int value, guint prop) {
  if (*field != value) {
    *field = value;
    g_object_notify_by_pspec(G_OBJECT(self), properties[prop]);
  }
}

static gboolean on_desktop_output(LumaContext *self, GStrv desktop) {
  if (self->outputs == NULL)
    return self->opening_windowed;
  for (guint i = 0; self->outputs[i]; i++)
    if (g_strv_contains((const char *const *)desktop, self->outputs[i]))
      return TRUE;
  return FALSE;
}

/* One place decides, so a late or vanished source never leaves a mix. */
static void resolve(LumaContext *self) {
  g_object_freeze_notify(G_OBJECT(self));
  const SessionFacts *portal = &self->from_portal, *shell = &self->from_shell;
  const SessionFacts *facts = portal->presentation ? portal : shell;
  const char *experience = facts->presentation;
  LumaPresentationMode presentation = self->base_presentation;
  if (experience)
    presentation = g_str_equal(experience, "desktop") ? LUMA_PRESENTATION_WINDOWED
                                                       : LUMA_PRESENTATION_FULLSCREEN_MOBILE;
  else
    experience = self->base_experience;
  const gboolean beside = g_strcmp0(experience, "tablet") == 0 && g_strcmp0(facts->posture, "tv") != 0 &&
                          facts->desktop_outputs && facts->desktop_outputs[0];
  const gboolean windowed = beside && on_desktop_output(self, facts->desktop_outputs);
  if (self->beside_desktop != beside) {
    self->beside_desktop = beside;
    g_object_notify_by_pspec(G_OBJECT(self), properties[PROP_PRESENTATION]); /* applied again by the window */
  }
  if (windowed) {
    experience = g_intern_static_string("desktop");
    presentation = LUMA_PRESENTATION_WINDOWED;
  }
  set_int(self, &self->status_height, windowed ? 0 : self->session_status_height, PROP_STATUS_HEIGHT);
  set_int(self, &self->gesture_height, windowed ? 0 : self->session_gesture_height, PROP_GESTURE_HEIGHT);
  if (g_strcmp0(self->experience, experience) != 0) {
    self->experience = experience;
    g_object_notify_by_pspec(G_OBJECT(self), properties[PROP_EXPERIENCE]);
  }
  if (self->presentation != presentation) {
    self->presentation = presentation;
    g_object_notify_by_pspec(G_OBJECT(self), properties[PROP_PRESENTATION]);
  }
  /* An older service without Posture keeps the system's answer. */
  const char *posture = facts->posture;
  gboolean tv = posture ? g_str_equal(posture, "tv") : self->base_tv;
  if (!self->tv_forced && self->tv != tv) {
    self->tv = tv;
    g_object_notify_by_pspec(G_OBJECT(self), properties[PROP_TV]);
  }
  int touch = portal->touch >= 0 ? portal->touch : shell->touch;
  LumaInputMode input = touch < 0 ? self->base_input : touch ? LUMA_INPUT_TOUCH : LUMA_INPUT_POINTER;
  if (self->input != input) {
    self->input = input;
    g_object_notify_by_pspec(G_OBJECT(self), properties[PROP_INPUT]);
  }
  g_object_thaw_notify(G_OBJECT(self));
}

static void apply_session(LumaContext *self) {
  SessionFacts facts = { NULL, NULL, -1, NULL };
  g_autoptr(GVariant) mode = g_dbus_proxy_get_cached_property(self->session, "Presentation");
  if (mode && g_variant_is_of_type(mode, G_VARIANT_TYPE_STRING))
    facts.presentation = known_presentation(g_variant_get_string(mode, NULL));
  /* The shell's effective posture (desktop, tablet, mobile or tv). */
  g_autoptr(GVariant) posture = g_dbus_proxy_get_cached_property(self->session, "Posture");
  if (posture && g_variant_is_of_type(posture, G_VARIANT_TYPE_STRING))
    facts.posture = g_intern_string(g_variant_get_string(posture, NULL));
  g_autoptr(GVariant) capabilities = g_dbus_proxy_get_cached_property(self->session, "InputCapabilities");
  gboolean touch;
  if (capabilities && g_variant_is_of_type(capabilities, G_VARIANT_TYPE("a{sb}")) &&
      g_variant_lookup(capabilities, "touchscreen", "b", &touch))
    facts.touch = touch;
  g_autoptr(GVariant) outputs = g_dbus_proxy_get_cached_property(self->session, "DesktopOutputs");
  if (outputs && g_variant_is_of_type(outputs, G_VARIANT_TYPE_STRING_ARRAY))
    facts.desktop_outputs = g_variant_dup_strv(outputs, NULL);
  g_strfreev(self->from_shell.desktop_outputs);
  self->from_shell = facts;
  resolve(self);
}

static void session_changed(GDBusProxy *proxy, GVariant *changed,
                            const char *const *invalidated, LumaContext *self) {
  (void)proxy; (void)changed; (void)invalidated;
  apply_session(self);
}

static void session_ready(GObject *source, GAsyncResult *result, gpointer data) {
  (void)source;
  g_autoptr(LumaContext) self = data;
  g_autoptr(GError) error = NULL;
  self->session = g_dbus_proxy_new_for_bus_finish(result, &error);
  if (self->session == NULL)
    return; /* Standalone apps retain their explicit environment fallback. */
  g_signal_connect_object(self->session, "g-properties-changed",
                          G_CALLBACK(session_changed), self, 0);
  apply_session(self);
}

/* One key of org.projectluma.presentation. */
static void portal_setting(LumaContext *self, const char *key, GVariant *value) {
  if (g_str_equal(key, "mode") && g_variant_is_of_type(value, G_VARIANT_TYPE_STRING)) {
    const char *mode = g_variant_get_string(value, NULL);
    if (g_str_equal(mode, "tv") || known_presentation(mode))
      self->from_portal.posture = g_intern_string(mode);
  } else if (g_str_equal(key, "presentation") && g_variant_is_of_type(value, G_VARIANT_TYPE_STRING)) {
    const char *presentation = known_presentation(g_variant_get_string(value, NULL));
    if (presentation)
      self->from_portal.presentation = presentation;
  } else if (g_str_equal(key, "touchscreen") && g_variant_is_of_type(value, G_VARIANT_TYPE_BOOLEAN)) {
    self->from_portal.touch = g_variant_get_boolean(value);
  } else if (g_str_equal(key, "status-height") && g_variant_is_of_type(value, G_VARIANT_TYPE_UINT32)) {
    self->session_status_height = (int)MIN(g_variant_get_uint32(value), (guint32)G_MAXINT);
  } else if (g_str_equal(key, "gesture-height") && g_variant_is_of_type(value, G_VARIANT_TYPE_UINT32)) {
    self->session_gesture_height = (int)MIN(g_variant_get_uint32(value), (guint32)G_MAXINT);
  } else if (g_str_equal(key, "client-fullscreen") && g_variant_is_of_type(value, G_VARIANT_TYPE_BOOLEAN)) {
    if (self->client_fullscreen != g_variant_get_boolean(value)) {
      self->client_fullscreen = !self->client_fullscreen;
      g_object_notify_by_pspec(G_OBJECT(self), properties[PROP_CLIENT_FULLSCREEN]);
    }
  } else if (g_str_equal(key, "desktop-outputs") && g_variant_is_of_type(value, G_VARIANT_TYPE_STRING_ARRAY)) {
    g_strfreev(self->from_portal.desktop_outputs);
    self->from_portal.desktop_outputs = g_variant_dup_strv(value, NULL);
  }
}

static void portal_signal(GDBusProxy *proxy, const char *sender, const char *signal,
                          GVariant *parameters, LumaContext *self) {
  (void)proxy; (void)sender;
  const char *namespace, *key;
  g_autoptr(GVariant) value = NULL;
  if (!g_str_equal(signal, "SettingChanged") ||
      !g_variant_is_of_type(parameters, G_VARIANT_TYPE("(ssv)")))
    return;
  g_variant_get(parameters, "(&s&sv)", &namespace, &key, &value);
  if (!g_str_equal(namespace, PRESENTATION_NAMESPACE))
    return;
  g_object_freeze_notify(G_OBJECT(self));
  portal_setting(self, key, value);
  resolve(self);
  g_object_thaw_notify(G_OBJECT(self));
}

static void portal_read(GObject *source, GAsyncResult *result, gpointer data) {
  g_autoptr(LumaContext) self = data;
  g_autoptr(GError) error = NULL;
  g_autoptr(GVariant) reply = g_dbus_proxy_call_finish(G_DBUS_PROXY(source), result, &error);
  g_autoptr(GVariant) keys = NULL;
  if (reply == NULL || !g_variant_is_of_type(reply, G_VARIANT_TYPE("(a{sa{sv}})")))
    return; /* No portal, or one without Luma's backend: ShellState1 decides. */
  g_autoptr(GVariant) namespaces = g_variant_get_child_value(reply, 0);
  keys = g_variant_lookup_value(namespaces, PRESENTATION_NAMESPACE, G_VARIANT_TYPE("a{sv}"));
  if (keys == NULL)
    return;
  GVariantIter iter;
  const char *key;
  GVariant *value;
  g_object_freeze_notify(G_OBJECT(self));
  g_variant_iter_init(&iter, keys);
  while (g_variant_iter_loop(&iter, "{&sv}", &key, &value))
    portal_setting(self, key, value);
  resolve(self);
  g_object_thaw_notify(G_OBJECT(self));
}

static void portal_ready(GObject *source, GAsyncResult *result, gpointer data) {
  (void)source;
  g_autoptr(LumaContext) self = data;
  g_autoptr(GError) error = NULL;
  GDBusProxy *portal = g_dbus_proxy_new_for_bus_finish(result, &error);
  if (portal == NULL)
    return;
  self->portal = portal;
  /* Subscribe before reading, so a change between the two is not lost. */
  g_signal_connect_object(portal, "g-signal", G_CALLBACK(portal_signal), self, 0);
  const char *namespaces[] = { PRESENTATION_NAMESPACE, NULL };
  g_dbus_proxy_call(portal, "ReadAll", g_variant_new("(^as)", namespaces),
                    G_DBUS_CALL_FLAGS_NONE, -1, NULL, portal_read,
                    g_object_ref(self));
}

static void luma_context_dispose(GObject *object) {
  LumaContext *self = LUMA_CONTEXT(object);
  g_clear_object(&self->session);
  g_clear_object(&self->portal);
  g_clear_pointer(&self->from_portal.desktop_outputs, g_strfreev);
  g_clear_pointer(&self->from_shell.desktop_outputs, g_strfreev);
  g_clear_pointer(&self->outputs, g_strfreev);
  G_OBJECT_CLASS(luma_context_parent_class)->dispose(object);
}
static void luma_context_get_property(GObject *o, guint id, GValue *v,
                                      GParamSpec *p) {
  LumaContext *s = LUMA_CONTEXT(o);
  switch (id) {
  case PROP_PRESENTATION:
    g_value_set_enum(v, s->presentation);
    break;
  case PROP_INPUT:
    g_value_set_enum(v, s->input);
    break;
  case PROP_EXPERIENCE:
    g_value_set_string(v, s->experience);
    break;
  case PROP_TV:
    g_value_set_boolean(v, s->tv);
    break;
  case PROP_STATUS_HEIGHT:
    g_value_set_int(v, s->status_height);
    break;
  case PROP_GESTURE_HEIGHT:
    g_value_set_int(v, s->gesture_height);
    break;
  case PROP_CLIENT_FULLSCREEN:
    g_value_set_boolean(v, s->client_fullscreen);
    break;
  default:
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, p);
  }
}
static void luma_context_set_property(GObject *o, guint id, const GValue *v,
                                      GParamSpec *p) {
  LumaContext *s = LUMA_CONTEXT(o);
  switch (id) {
  case PROP_PRESENTATION:
    s->presentation = s->base_presentation = g_value_get_enum(v);
    s->experience = s->base_experience =
        s->presentation == LUMA_PRESENTATION_WINDOWED ? "desktop" : "mobile";
    break;
  case PROP_INPUT:
    s->input = s->base_input = g_value_get_enum(v);
    break;
  default:
    G_OBJECT_WARN_INVALID_PROPERTY_ID(o, id, p);
  }
}
static void luma_context_class_init(LumaContextClass *k) {
  GObjectClass *o = G_OBJECT_CLASS(k);
  o->get_property = luma_context_get_property;
  o->set_property = luma_context_set_property;
  o->dispose = luma_context_dispose;
  properties[PROP_PRESENTATION] = g_param_spec_enum(
      "presentation", NULL, NULL, LUMA_TYPE_PRESENTATION_MODE,
      LUMA_PRESENTATION_WINDOWED,
      G_PARAM_READWRITE | G_PARAM_CONSTRUCT_ONLY | G_PARAM_STATIC_STRINGS);
  properties[PROP_INPUT] = g_param_spec_enum(
      "input", NULL, NULL, LUMA_TYPE_INPUT_MODE, LUMA_INPUT_POINTER,
      G_PARAM_READWRITE | G_PARAM_CONSTRUCT_ONLY | G_PARAM_STATIC_STRINGS);
  properties[PROP_EXPERIENCE] = g_param_spec_string(
      "experience", NULL, NULL, "desktop", G_PARAM_READABLE | G_PARAM_STATIC_STRINGS);
  /* TV posture (docs/developer-platform/tv-mode.md): independent of the
   * presentation, which stays a desktop's underneath. */
  properties[PROP_TV] = g_param_spec_boolean(
      "tv", NULL, NULL, FALSE, G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY | G_PARAM_STATIC_STRINGS);
  /* The Shell's status and gesture bars over a full-screen window, in logical
   * pixels; 0 on the desktop or when unknown (ADR-058). */
  properties[PROP_STATUS_HEIGHT] = g_param_spec_int(
      "status-height", NULL, NULL, 0, G_MAXINT, 0,
      G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY | G_PARAM_STATIC_STRINGS);
  properties[PROP_GESTURE_HEIGHT] = g_param_spec_int(
      "gesture-height", NULL, NULL, 0, G_MAXINT, 0,
      G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY | G_PARAM_STATIC_STRINGS);
  /* Whether full screen on a tablet or phone is the application's own request.
   * An older Shell makes every window full screen there and does not say. */
  properties[PROP_CLIENT_FULLSCREEN] = g_param_spec_boolean(
      "client-fullscreen", NULL, NULL, FALSE,
      G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY | G_PARAM_STATIC_STRINGS);
  g_object_class_install_properties(o, N_PROPS, properties);
}
static void luma_context_init(LumaContext *s) {
  s->presentation = LUMA_PRESENTATION_WINDOWED;
  s->input = LUMA_INPUT_POINTER;
  s->experience = s->base_experience = "desktop";
  s->from_portal = (SessionFacts){ NULL, NULL, -1, NULL };
  s->from_shell = (SessionFacts){ NULL, NULL, -1, NULL };
}
LumaContext *luma_context_new(LumaPresentationMode p, LumaInputMode i) {
  return g_object_new(LUMA_TYPE_CONTEXT, "presentation", p, "input", i, NULL);
}

gboolean luma_context_get_beside_desktop(LumaContext *self) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(self), FALSE);
  return self->beside_desktop;
}

void luma_context_set_outputs(LumaContext *self, const char *const *outputs, gboolean opening_windowed) {
  g_return_if_fail(LUMA_IS_CONTEXT(self));
  g_strfreev(self->outputs);
  self->outputs = g_strdupv((char **)outputs);
  self->opening_windowed = opening_windowed;
  resolve(self);
}

static gboolean is_touch_profile(void) {
  const char *d = g_getenv("LUMA_DEVICE_CLASS");
  if (g_strcmp0(d, "desktop") == 0)
    return FALSE;
  if (g_strcmp0(d, "handheld") == 0 || g_strcmp0(d, "tablet") == 0 ||
      g_strcmp0(d, "mobile") == 0)
    return TRUE;
  g_autofree char *contents = NULL;
  if (g_file_get_contents("/etc/luma-device-class", &contents, NULL, NULL)) {
    g_strstrip(contents);
    return g_strcmp0(contents, "handheld") == 0 || g_strcmp0(contents, "tablet") == 0 ||
           g_strcmp0(contents, "mobile") == 0;
  }
  return FALSE;
}
LumaContext *luma_context_new_from_environment(void) {
  gboolean handheld = is_touch_profile();
  const char *p = g_getenv("LUMA_PRESENTATION_MODE");
  const char *i = g_getenv("LUMA_INPUT_MODE");
  LumaPresentationMode pm = handheld ? LUMA_PRESENTATION_FULLSCREEN_MOBILE
                                     : LUMA_PRESENTATION_WINDOWED;
  LumaInputMode im = handheld ? LUMA_INPUT_TOUCH : LUMA_INPUT_POINTER;
  if (p) {
    if (g_str_equal(p, "windowed"))
      pm = LUMA_PRESENTATION_WINDOWED;
    else if (g_str_equal(p, "fullscreen-mobile"))
      pm = LUMA_PRESENTATION_FULLSCREEN_MOBILE;
    else
      g_warning("Ignoring invalid LUMA_PRESENTATION_MODE=%s", p);
  }
  if (i) {
    if (g_str_equal(i, "pointer"))
      im = LUMA_INPUT_POINTER;
    else if (g_str_equal(i, "touch"))
      im = LUMA_INPUT_TOUCH;
    else
      g_warning("Ignoring invalid LUMA_INPUT_MODE=%s", i);
  }
  LumaContext *context = luma_context_new(pm, im);
  const char *posture = g_getenv("LUMA_POSTURE");
  context->tv_forced = posture != NULL && *posture != '\0';
  context->tv = context->base_tv = luma_ui_tv_posture();
  /* Settings is always reachable from a sandbox; ShellState1 needs a
   * talk-name, which a sandboxed app should not have. */
  g_dbus_proxy_new_for_bus(G_BUS_TYPE_SESSION,
      G_DBUS_PROXY_FLAGS_DO_NOT_LOAD_PROPERTIES, NULL,
      "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
      "org.freedesktop.portal.Settings", NULL, portal_ready, g_object_ref(context));
  g_dbus_proxy_new_for_bus(G_BUS_TYPE_SESSION, G_DBUS_PROXY_FLAGS_NONE, NULL,
      "org.project_luma.ShellState1", "/org/project_luma/ShellState1",
      "org.project_luma.ShellState1", NULL, session_ready, g_object_ref(context));
  return context;
}
LumaPresentationMode luma_context_get_presentation(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), LUMA_PRESENTATION_WINDOWED);
  return s->presentation;
}
LumaInputMode luma_context_get_input(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), LUMA_INPUT_POINTER);
  return s->input;
}
gboolean luma_context_get_decorated(LumaContext *s) {
  return luma_context_get_presentation(s) == LUMA_PRESENTATION_WINDOWED;
}
gboolean luma_context_get_touch_targets(LumaContext *s) {
  return luma_context_get_input(s) == LUMA_INPUT_TOUCH;
}

gboolean luma_context_get_tv(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), FALSE);
  return s->tv;
}

int luma_context_get_status_height(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), 0);
  return s->status_height;
}

int luma_context_get_gesture_height(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), 0);
  return s->gesture_height;
}

gboolean luma_context_get_client_fullscreen(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), FALSE);
  return s->client_fullscreen;
}

const char *luma_context_get_experience(LumaContext *s) {
  g_return_val_if_fail(LUMA_IS_CONTEXT(s), "desktop");
  return s->experience;
}
