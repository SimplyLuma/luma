// SPDX-License-Identifier: Apache-2.0
package org.projectluma.keyboardspacetest;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.PixelCopy;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.WebView;
import android.widget.EditText;
import android.widget.LinearLayout;

/** A native field over a web page with email and password fields; logs sizes and the page's colour share. */
public final class Main extends Activity {
    private static final String PAGE = "<meta name=viewport content='width=device-width'>"
            + "<style>body{background:#2060c0;margin:0}input{position:absolute;left:0;width:90%;height:40px}</style>"
            + "<body><input type=email style='top:0'><input type=password style='top:60px'><div style='height:4000px'>";
    private final Handler main = new Handler(Looper.getMainLooper());
    private WebView web;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        final LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setFitsSystemWindows(true);
        root.addView(new EditText(this), new LinearLayout.LayoutParams(-1, 150));
        web = new WebView(this);
        root.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);
        web.loadData(PAGE.replace("#", "%23"), "text/html", "utf-8");
        main.post(this::report);
    }

    private void report() {
        main.postDelayed(this::report, 200);
        final View decor = getWindow().getDecorView();
        final WindowInsets insets = decor.getRootWindowInsets();
        if (insets == null || web.getHeight() < 0 || decor.getHeight() == 0) return;
        final int[] at = new int[2];
        web.getLocationOnScreen(at);
        final View focus = getCurrentFocus();
        final String state = "window=" + decor.getHeight() + " web=" + web.getHeight() + " top=" + at[1]
                + " scale=" + (int) (getResources().getDisplayMetrics().density * 100)
                + " ime=" + insets.getInsets(WindowInsets.Type.ime()).bottom
                + " shown=" + insets.isVisible(WindowInsets.Type.ime())
                + " focus=" + (focus == web ? "web" : focus == null ? "none" : "native");
        final Bitmap copy = Bitmap.createBitmap(40, 40, Bitmap.Config.ARGB_8888);
        PixelCopy.request(getWindow(), copy, result -> {
            int page = 0;
            for (int i = 0; i < 1600; i++) {
                final int c = copy.getPixel(i % 40, i / 40);
                if (Color.blue(c) > 150 && Color.red(c) < 90) page++;
            }
            Log.i("KeyboardSpace", state + " page=" + page / 16);
        }, main);
    }
}
