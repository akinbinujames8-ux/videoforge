package com.kakudev.videoforge;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Gravity;
import android.view.ViewGroup;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.TextView;

public class MainActivity extends Activity {
    private static final String DEFAULT_URL = "http://10.38.133.172:8000";

    private SharedPreferences prefs;
    private WebView web;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences("videoforge", MODE_PRIVATE);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        web.setBackgroundColor(Color.BLACK);
        web.addJavascriptInterface(new Bridge(), "VideoForge");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    showOffline();
                }
            }
        });
        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        TextView gear = new TextView(this);
        gear.setText("\u2699");
        gear.setTextColor(Color.WHITE);
        gear.setTextSize(19);
        gear.setGravity(Gravity.CENTER);
        gear.setAlpha(0.5f);
        FrameLayout.LayoutParams gp = new FrameLayout.LayoutParams(dp(44), dp(44), Gravity.TOP | Gravity.END);
        gp.topMargin = dp(8);
        gp.rightMargin = dp(8);
        gear.setOnClickListener(v -> showSettings());
        root.addView(gear, gp);

        setContentView(root);
        web.loadUrl(prefs.getString("url", DEFAULT_URL));
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private void showOffline() {
        String url = prefs.getString("url", DEFAULT_URL);
        String html = "<!doctype html><html><body style='background:#05060a;color:#e8eaf2;"
                + "font-family:sans-serif;display:flex;align-items:center;justify-content:center;"
                + "height:100vh;margin:0;text-align:center'>"
                + "<div><div style='font-size:40px;margin-bottom:12px'>\u26a1</div>"
                + "<h2 style='margin:0 0 8px;font-weight:600'>render server unreachable</h2>"
                + "<p style='color:#7c8298;font-size:13px'>" + url + "</p>"
                + "<button onclick='VideoForge.retry()' style='margin-top:20px;padding:12px 24px;"
                + "border-radius:24px;border:0;background:#00f5d4;color:#03110e;font-weight:700;font-size:14px'>retry</button> "
                + "<button onclick='VideoForge.settings()' style='margin-top:20px;padding:12px 24px;"
                + "border-radius:24px;border:1px solid #2a3040;background:transparent;color:#e8eaf2;font-size:14px'>server</button>"
                + "</div></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showSettings() {
        EditText input = new EditText(this);
        input.setText(prefs.getString("url", DEFAULT_URL));
        input.setHint(DEFAULT_URL);
        new AlertDialog.Builder(this)
                .setTitle("Render server")
                .setMessage("Base URL of the VIDEOFORGE server")
                .setView(input)
                .setPositiveButton("Save", (d, w) -> {
                    String url = input.getText().toString().trim();
                    if (url.isEmpty()) {
                        return;
                    }
                    if (!url.startsWith("http://") && !url.startsWith("https://")) {
                        url = "http://" + url;
                    }
                    prefs.edit().putString("url", url).apply();
                    web.loadUrl(url);
                })
                .setNegativeButton("Cancel", null)
                .setNeutralButton("Reload", (d, w) -> web.loadUrl(prefs.getString("url", DEFAULT_URL)))
                .show();
    }

    private class Bridge {
        @JavascriptInterface
        public void retry() {
            runOnUiThread(() -> web.loadUrl(prefs.getString("url", DEFAULT_URL)));
        }

        @JavascriptInterface
        public void settings() {
            runOnUiThread(MainActivity.this::showSettings);
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            web.destroy();
        }
        super.onDestroy();
    }
}
