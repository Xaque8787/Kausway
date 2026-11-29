package io.github.xaque8787.kausway.companion;

import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;
import java.net.HttpURLConnection;
import java.net.URL;

/** Test-only external application. It must not depend on the target APK's Kotlin/SDK classes. */
public final class ConsumerActivity extends Activity {
    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        TextView result = new TextView(this);
        result.setText("Requesting local server…");
        result.setTextSize(24);
        setContentView(result);
        String address = getIntent().getStringExtra("url");
        if (address == null) return;
        new Thread(() -> {
            String text;
            try {
                HttpURLConnection request = (HttpURLConnection) new URL(address).openConnection();
                request.setConnectTimeout(15000);
                request.setReadTimeout(15000);
                request.setRequestProperty("Range", "bytes=10-19");
                try {
                    int code = request.getResponseCode();
                    int count = 0;
                    try (java.io.InputStream stream = request.getInputStream()) {
                        byte[] buffer = new byte[1024];
                        int read;
                        while ((read = stream.read(buffer)) != -1) count += read;
                    }
                    text = "Range: " + code + "; bytes: " + count;
                } finally { request.disconnect(); }
            } catch (Exception error) {
                text = "Request failed: " + error.getClass().getSimpleName();
            }
            String completed = text;
            android.util.Log.i("KauswayFixture", completed + "; consumer UID: " + android.os.Process.myUid());
            runOnUiThread(() -> result.setText(completed));
        }).start();
    }
}
