package io.github.xaque8787.kausway.companion;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Messenger;
import android.os.ResultReceiver;
import android.widget.TextView;
import java.net.HttpURLConnection;
import java.net.URL;

/** Test-only external application. It must not depend on the target APK's Kotlin/SDK classes. */
public final class ConsumerActivity extends Activity {
    public static final String RECEIVER = "consumer_receiver";
    public static final int STATE = 1;
    public static final int HTTP_RESULT = 2;
    public static final int DESTROYED = 3;
    public static final int CLOSE = 4;
    private ResultReceiver receiver;
    private Messenger controller;
    private boolean resumed;
    private boolean focused;
    private volatile boolean destroyed;
    private volatile HttpURLConnection request;
    private int status = -1;
    private int bytes;
    private String error;
    private boolean complete;

    private void report(int event) {
        if (receiver == null) return;
        Bundle state = new Bundle();
        state.putParcelable("controller", controller);
        state.putInt("uid", android.os.Process.myUid());
        state.putInt("pid", android.os.Process.myPid());
        state.putBoolean("resumed", resumed);
        state.putBoolean("focused", focused);
        state.putBoolean("destroyed", destroyed);
        state.putBoolean("complete", complete);
        state.putInt("status", status);
        state.putInt("bytes", bytes);
        state.putString("error", error);
        receiver.send(event, state);
    }

    @SuppressWarnings("deprecation")
    @Override public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        receiver = getIntent().getParcelableExtra(RECEIVER);
        controller = new Messenger(new Handler(Looper.getMainLooper(), message -> {
            if (message.what != CLOSE) return false;
            finishAndRemoveTask();
            return true;
        }));
        TextView result = new TextView(this);
        result.setText("Requesting local server…");
        result.setTextSize(24);
        setContentView(result);
        report(STATE);
        String address = getIntent().getStringExtra("url");
        new Thread(() -> {
            int response = -1;
            int count = 0;
            String problem = null;
            try {
                HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
                request = connection;
                connection.setConnectTimeout(15000);
                connection.setReadTimeout(15000);
                connection.setRequestProperty("Range", "bytes=10-19");
                try {
                    if (destroyed) return;
                    response = connection.getResponseCode();
                    try (java.io.InputStream stream = connection.getInputStream()) {
                        byte[] buffer = new byte[1024];
                        int read;
                        while ((read = stream.read(buffer)) != -1) count += read;
                    }
                } finally { connection.disconnect(); request = null; }
            } catch (Exception failure) {
                // Report only the type; exception messages can contain request URLs.
                problem = failure.getClass().getSimpleName();
            }
            int code = response;
            int size = count;
            String failure = problem;
            runOnUiThread(() -> {
                if (destroyed) return;
                status = code;
                bytes = size;
                error = failure;
                complete = true;
                String text = failure == null ? "Range: " + status + "; bytes: " + bytes
                    : "Request failed: " + failure;
                result.setText(text);
                android.util.Log.i("KauswayFixture", text + "; consumer UID: " + android.os.Process.myUid());
                report(HTTP_RESULT);
            });
        }, "kausway-test-consumer").start();
    }

    @Override protected void onResume() { super.onResume(); resumed = true; report(STATE); }
    @Override protected void onPause() { resumed = false; report(STATE); super.onPause(); }
    @Override public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        focused = hasFocus;
        report(STATE);
    }
    @Override protected void onDestroy() {
        destroyed = true;
        resumed = false;
        focused = false;
        HttpURLConnection pending = request;
        if (pending != null) pending.disconnect();
        super.onDestroy();
        report(DESTROYED);
    }
}
