// SPDX-License-Identifier: MPL-2.0
package org.projectluma.beam.tv;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.util.Log;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.webkit.ConsoleMessage;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.net.InetAddress;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Luma Beam for Fire TV and Android TV. Shows the Beam receiver page served by the Luma
 * sender in a WebView (WebRTC). Launch inputs, in order:
 *  - Fire TV DIAL: extra com.amazon.extra.DIAL_PARAM = "u=<sender url>&c=<room code>"
 *  - an intent with data http://SENDER:PORT/#CODE or extras "url" and "code" (adb, tests)
 *  - nothing: a start page lists Beam senders found on the LAN and takes a code.
 * Only LAN addresses are ever loaded.
 */
public class BeamActivity extends Activity {
    static final String DIAL_PARAM = "com.amazon.extra.DIAL_PARAM";
    static final String SERVICE_TYPE = "_luma-beam-web._tcp.";
    static final String TAG = "BeamActivity";

    private WebView web;
    private NsdManager nsd;
    private NsdManager.DiscoveryListener discovery;
    private WifiManager.MulticastLock multicastLock;
    private final Map<String, String> senders = new LinkedHashMap<>();

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        web = new WebView(this);
        web.setSystemUiVisibility(View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(ConsoleMessage message) {
                Log.i(TAG, "page: " + message.message());
                return true;
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                return !(isLanUrl(url) || url.startsWith("file:///android_asset/"));
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                Log.w(TAG, "load failed: " + request.getUrl() + ": " + error.getDescription());
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                Log.i(TAG, "loaded " + url);
            }
        });
        web.addJavascriptInterface(new Bridge(), "BeamTV");
        setContentView(web);
        open(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        open(intent);
    }

    private void open(Intent intent) {
        String[] target = parseLaunch(intent);
        if (target != null) {
            stopDiscovery();
            web.loadUrl(receiverUrl(target[0], target[1]));
        } else {
            web.loadUrl("file:///android_asset/start.html");
            startDiscovery();
        }
    }

    /** {url, code} from a launch intent, or null. */
    static String[] parseLaunch(Intent intent) {
        if (intent == null) return null;
        String url = null, code = null;
        String dial = intent.getStringExtra(DIAL_PARAM);
        if (dial != null) {
            Uri q = Uri.parse("beam://dial/?" + dial); // hierarchical, so getQueryParameter works
            url = q.getQueryParameter("u");
            code = q.getQueryParameter("c");
        } else if (intent.getData() != null) {
            Uri data = intent.getData();
            code = data.getFragment();
            url = data.buildUpon().fragment(null).build().toString();
        } else {
            url = intent.getStringExtra("url");
            code = intent.getStringExtra("code");
        }
        if (url == null || code == null || !code.matches("[0-9]{4,10}") || !isLanUrl(url)) return null;
        return new String[] {url, code};
    }

    static String receiverUrl(String url, String code) {
        Uri base = Uri.parse(url);
        return base.buildUpon().path("/").clearQuery().appendQueryParameter("tv", "1").fragment(code).build().toString();
    }

    /** http(s) to a private, link-local or loopback IPv4/IPv6 literal, or a .local name. */
    static boolean isLanUrl(String url) {
        Uri uri = Uri.parse(url);
        String scheme = uri.getScheme(), host = uri.getHost();
        if (host == null || !("http".equals(scheme) || "https".equals(scheme))) return false;
        if (host.endsWith(".local")) return true;
        if (!host.matches("[0-9.]+") && !host.contains(":")) return false; // literals only: no DNS lookups
        try {
            InetAddress address = InetAddress.getByName(host);
            return address.isSiteLocalAddress() || address.isLinkLocalAddress() || address.isLoopbackAddress()
                    || (address.getAddress().length == 16 && (address.getAddress()[0] & 0xfe) == 0xfc);
        } catch (Exception e) {
            return false;
        }
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (event.getKeyCode() == KeyEvent.KEYCODE_BACK && event.getAction() == KeyEvent.ACTION_UP
                && web.getUrl() != null && web.getUrl().startsWith("http")) {
            web.loadUrl("about:blank"); // closes the session; the sender sees the receiver leave
            open(new Intent());
            return true;
        }
        return super.dispatchKeyEvent(event);
    }

    private void startDiscovery() {
        if (discovery != null) return;
        WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wifi != null) {
            multicastLock = wifi.createMulticastLock("beam");
            multicastLock.acquire();
        }
        nsd = (NsdManager) getSystemService(Context.NSD_SERVICE);
        discovery = new NsdManager.DiscoveryListener() {
            @Override public void onStartDiscoveryFailed(String type, int error) { discovery = null; }
            @Override public void onStopDiscoveryFailed(String type, int error) { }
            @Override public void onDiscoveryStarted(String type) { }
            @Override public void onDiscoveryStopped(String type) { }
            @Override public void onServiceLost(NsdServiceInfo info) {
                synchronized (senders) { senders.remove(info.getServiceName()); }
            }
            @Override public void onServiceFound(NsdServiceInfo info) {
                nsd.resolveService(info, new NsdManager.ResolveListener() {
                    @Override public void onResolveFailed(NsdServiceInfo i, int error) { }
                    @Override public void onServiceResolved(NsdServiceInfo i) {
                        String host = i.getHost().getHostAddress();
                        if (host.contains(":")) host = "[" + host + "]";
                        synchronized (senders) { senders.put(i.getServiceName(), "http://" + host + ":" + i.getPort() + "/"); }
                    }
                });
            }
        };
        nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, discovery);
    }

    private void stopDiscovery() {
        if (discovery != null) {
            try { nsd.stopServiceDiscovery(discovery); } catch (IllegalArgumentException ignored) { }
            discovery = null;
        }
        if (multicastLock != null && multicastLock.isHeld()) multicastLock.release();
    }

    @Override
    protected void onDestroy() {
        stopDiscovery();
        web.destroy();
        super.onDestroy();
    }

    /** For the bundled start page only (file:///android_asset/start.html). */
    final class Bridge {
        @JavascriptInterface
        public String senders() {
            JSONArray list = new JSONArray();
            synchronized (senders) {
                for (Map.Entry<String, String> e : senders.entrySet()) {
                    try {
                        list.put(new JSONObject().put("name", e.getKey()).put("url", e.getValue()));
                    } catch (JSONException ignored) { }
                }
            }
            return list.toString();
        }

        @JavascriptInterface
        public void join(String url, String code) {
            Intent intent = new Intent().putExtra("url", url).putExtra("code", code);
            if (parseLaunch(intent) != null) runOnUiThread(() -> open(intent));
        }
    }
}
