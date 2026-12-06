package com.binclean.app;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.GeolocationPermissions;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import androidx.core.content.FileProvider;
import androidx.exifinterface.media.ExifInterface;

import java.io.File;
import java.io.FileOutputStream;
import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * Thin WebView shell around the BinClean web app.
 *
 * Geotagged camera: while the report page is open the app keeps a foreground
 * location fix warm, so when "Take photo" fires the shutter the fix is seconds
 * old. The captured photo is stamped with GPS + capture date/time and handed
 * to the web page's file input; the same coordinates are pushed into the page
 * via {@code window.__bcNativeCapture(lat, lon, iso, acc)} so the report pin
 * is the place the photo was actually taken. Stale fixes (>90 s) are never
 * used — the stamp says "GPS unavailable" and the pin falls back to the web
 * page's own (foreground) geolocation.
 */
public class MainActivity extends Activity {

    private static final String START_URL = "https://binclean.pokemongocoordinate.online";
    private static final int REQ_FILE = 1001;
    private static final int REQ_GEO = 1002;
    private static final int REQ_CAPTURE = 1003;
    private static final int REQ_CAPTURE_GEO = 1004;

    /** A fix older than this is not trusted for the stamp. */
    private static final long FIX_MAX_AGE_MS = 90_000;
    /** Rounding for the stamped (publicly visible) coordinates: 4 dp ≈ 11 m. */
    private static final int STAMP_DECIMALS = 4;
    /** Long side cap for the stamped bitmap to bound memory on low-RAM devices. */
    private static final int STAMP_MAX_SIDE = 1600;

    private WebView webView;
    private ValueCallback<Uri[]> filePathCallback;
    private GeolocationPermissions.Callback geoCallback;
    private String geoOrigin;

    // --- geotagged capture state -------------------------------------------
    private File captureFile;
    private boolean captureActive;
    private boolean pendingCameraLaunch;
    private boolean stampCapture;
    private String restoredCapturePath;

    // --- warm location tracking (only while the report page is open) ------
    private LocationManager locationManager;
    private LocationListener trackingListener;
    private Location bestFix;
    private boolean tracking;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        webView = new WebView(this);
        setContentView(webView);

        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setGeolocationEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        // Identify the app in HTTP requests (tile providers' usage policies expect it)
        s.setUserAgentString(s.getUserAgentString() + " BinCleanApp/1.1");

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri url = request.getUrl();
                String scheme = url.getScheme();
                if ("http".equals(scheme) || "https".equals(scheme)) {
                    return false; // keep web app navigation inside the WebView
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, url));
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                syncTrackingWith(url);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                syncTrackingWith(url);
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onGeolocationPermissionsShowPrompt(String origin,
                                                           GeolocationPermissions.Callback callback) {
                // Never hand location to anything but the site this app ships for.
                if (!isTrustedOrigin(origin)) {
                    callback.invoke(origin, false, false);
                    return;
                }
                if (hasLocationPermission()) {
                    callback.invoke(origin, true, false);
                    return;
                }
                // Invoke any previous pending callback before replacing it —
                // WebKit expects each callback to be settled exactly once.
                if (geoCallback != null) {
                    geoCallback.invoke(geoOrigin, false, false);
                }
                geoCallback = callback;
                geoOrigin = origin;
                requestPermissions(new String[]{
                        Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION
                }, REQ_GEO);
            }

            @Override
            public void onGeolocationPermissionsHidePrompt() {
                if (geoCallback != null) {
                    geoCallback.invoke(geoOrigin, false, false);
                    geoCallback = null;
                    geoOrigin = null;
                }
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;
                // report.js sets capture="environment" only for the "Take photo"
                // button. Only the citizen report page gets the geotagged camera;
                // admin proof uploads fall back to a plain picker.
                if (params.isCaptureEnabled()) {
                    boolean reportPage = isReportPage(webView.getUrl());
                    return startCapture(reportPage);
                }
                return openGallery();
            }
        });

        if (savedInstanceState != null) {
            restoredCapturePath = savedInstanceState.getString("capturePath");
            if (webView.restoreState(savedInstanceState) == null) {
                webView.loadUrl(START_URL);
            }
            if (restoredCapturePath != null) {
                captureActive = true;
                captureFile = new File(restoredCapturePath);
            }
        } else {
            webView.loadUrl(START_URL);
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        webView.saveState(outState);
        outState.putString("capturePath",
                captureActive && captureFile != null ? captureFile.getAbsolutePath() : null);
    }

    @Override
    protected void onDestroy() {
        stopTracking();
        if (geoCallback != null) {
            geoCallback.invoke(geoOrigin, false, false);
            geoCallback = null;
            geoOrigin = null;
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private boolean hasLocationPermission() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION)
                        == PackageManager.PERMISSION_GRANTED;
    }

    /* ------------------------------------------------ warm location tracking */

    /** Only the site the app is built for gets geolocation and camera bridging. */
    private boolean isTrustedOrigin(String url) {
        if (url == null) return false;
        Uri site = Uri.parse(START_URL);
        Uri u = Uri.parse(url);
        return "https".equals(u.getScheme())
                && site.getHost() != null && site.getHost().equals(u.getHost());
    }

    /** The citizen report page — note "/reports/1" is a different page. */
    private boolean isReportPage(String url) {
        if (!isTrustedOrigin(url)) return false;
        String path = Uri.parse(url).getPath();
        return "/report".equals(path) || "/uploadpage".equals(path);
    }

    private void syncTrackingWith(String url) {
        boolean want = isReportPage(url);
        if (want) {
            startTracking();
        } else {
            stopTracking();
        }
    }

    private void startTracking() {
        if (tracking || !hasLocationPermission()) {
            return;
        }
        try {
            locationManager = (LocationManager) getSystemService(LOCATION_SERVICE);
            if (locationManager == null) {
                return;
            }
            trackingListener = new LocationListener() {
                @Override
                public void onLocationChanged(Location location) {
                    trackFix(location);
                }

                @Override
                public void onStatusChanged(String provider, int status, Bundle extras) {
                }

                @Override
                public void onProviderEnabled(String provider) {
                }

                @Override
                public void onProviderDisabled(String provider) {
                }
            };
            for (String provider : new String[]{
                    LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER}) {
                try {
                    locationManager.requestLocationUpdates(
                            provider, 1000L, 0f, trackingListener);
                } catch (Exception ignored) {
                    // provider missing or disabled on this device
                }
            }
            tracking = true;
        } catch (SecurityException ignored) {
        }
    }

    private void stopTracking() {
        if (locationManager != null && trackingListener != null) {
            try {
                locationManager.removeUpdates(trackingListener);
            } catch (SecurityException ignored) {
            }
        }
        trackingListener = null;
        tracking = false;
    }

    /** Keep the best-accuracy fix from the last 2 minutes (a fresh but coarse
     *  network fix must not displace an accurate GPS fix from a second ago). */
    private void trackFix(Location location) {
        if (location == null) {
            return;
        }
        long now = System.currentTimeMillis();
        if (bestFix == null || now - bestFix.getTime() > 120_000L) {
            bestFix = location;
            return;
        }
        if (location.hasAccuracy()
                && (!bestFix.hasAccuracy()
                    || location.getAccuracy() < bestFix.getAccuracy())) {
            bestFix = location;
        }
    }

    /** The fix used for the stamp: no older than FIX_MAX_AGE_MS, else null. */
    private Location resolveCaptureFix() {
        long now = System.currentTimeMillis();
        if (bestFix != null && now - bestFix.getTime() <= FIX_MAX_AGE_MS) {
            return bestFix;
        }
        // Process was likely restarted — accept only a very recent last-known fix.
        try {
            if (locationManager == null) {
                locationManager = (LocationManager) getSystemService(LOCATION_SERVICE);
            }
            if (locationManager != null) {
                for (String provider : new String[]{
                        LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER}) {
                    Location last = locationManager.getLastKnownLocation(provider);
                    if (last != null && now - last.getTime() <= 45_000L) {
                        if (bestFix == null || last.getTime() > bestFix.getTime()
                                || (last.hasAccuracy() && (!bestFix.hasAccuracy()
                                    || last.getAccuracy() < bestFix.getAccuracy()))) {
                            bestFix = last;
                        }
                    }
                }
            }
        } catch (SecurityException ignored) {
        }
        if (bestFix != null && now - bestFix.getTime() <= FIX_MAX_AGE_MS) {
            return bestFix;
        }
        return null;
    }

    /* --------------------------------------------------------- file chooser */

    private File capturesDir() {
        File dir = new File(getCacheDir(), "captures");
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        return dir;
    }

    private void pruneOldCaptures() {
        File dir = capturesDir();
        File[] files = dir.listFiles();
        if (files == null) {
            return;
        }
        long cutoff = System.currentTimeMillis() - 24L * 60 * 60 * 1000;
        for (File f : files) {
            if (f.lastModified() < cutoff) {
                //noinspection ResultOfMethodCallIgnored
                f.delete();
            }
        }
    }

    private boolean openGallery() {
        Intent content = new Intent(Intent.ACTION_GET_CONTENT);
        content.addCategory(Intent.CATEGORY_OPENABLE);
        content.setType("image/*");
        try {
            startActivityForResult(Intent.createChooser(content, "Add a photo"), REQ_FILE);
            return true;
        } catch (Exception e) {
            ValueCallback<Uri[]> callback = filePathCallback;
            filePathCallback = null;
            if (callback != null) {
                callback.onReceiveValue(null);
            }
            return false;
        }
    }

    /**
     * @param stamp true for the citizen report page (geotag stamp + bridge),
     *              false for other capture="environment" inputs (admin proof).
     */
    private boolean startCapture(boolean stamp) {
        pruneOldCaptures();
        captureFile = new File(capturesDir(),
                "capture-" + System.currentTimeMillis() + ".jpg");
        captureActive = true;
        stampCapture = stamp;
        if (!hasLocationPermission()) {
            // The camera cannot be opened on top of a permission dialog, so
            // defer launching until the user answers; grant or deny, we proceed.
            pendingCameraLaunch = true;
            requestPermissions(new String[]{
                    Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION
            }, REQ_CAPTURE_GEO);
            return true;
        }
        return launchCamera();
    }

    private boolean launchCamera() {
        if (!captureActive || captureFile == null) {
            return openGallery();
        }
        try {
            Uri output = FileProvider.getUriForFile(
                    this, "com.binclean.app.fileprovider", captureFile);
            Intent intent = new Intent(android.provider.MediaStore.ACTION_IMAGE_CAPTURE);
            intent.putExtra(android.provider.MediaStore.EXTRA_OUTPUT, output);
            intent.setClipData(ClipData.newRawUri("capture", output));
            intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    | Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivityForResult(intent, REQ_CAPTURE);
            return true;
        } catch (Exception e) {
            // No camera app — fall back to the gallery chooser rather than failing silently.
            //noinspection ResultOfMethodCallIgnored
            captureFile.delete();
            captureFile = null;
            captureActive = false;
            return openGallery();
        }
    }

    /* ------------------------------------------------------------- stamping */

    private Date captureTime(File file, Date fallback) {
        try {
            ExifInterface exif = new ExifInterface(file.getAbsolutePath());
            String s = exif.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL);
            if (s != null) {
                return new SimpleDateFormat("yyyy:MM:dd HH:mm:ss", Locale.US).parse(s);
            }
        } catch (Exception ignored) {
        }
        return fallback;
    }

    private Bitmap applyExifRotation(File file, Bitmap bmp) {
        try {
            ExifInterface exif = new ExifInterface(file.getAbsolutePath());
            int orientation = exif.getAttributeInt(
                    ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL);
            Matrix m = new Matrix();
            switch (orientation) {
                case ExifInterface.ORIENTATION_ROTATE_90:
                    m.postRotate(90);
                    break;
                case ExifInterface.ORIENTATION_ROTATE_180:
                    m.postRotate(180);
                    break;
                case ExifInterface.ORIENTATION_ROTATE_270:
                    m.postRotate(270);
                    break;
                case ExifInterface.ORIENTATION_FLIP_HORIZONTAL:
                    m.postScale(-1, 1);
                    break;
                case ExifInterface.ORIENTATION_FLIP_VERTICAL:
                    m.postScale(1, -1);
                    break;
                case ExifInterface.ORIENTATION_TRANSPOSE:
                    m.postRotate(90);
                    m.postScale(-1, 1);
                    break;
                case ExifInterface.ORIENTATION_TRANSVERSE:
                    m.postRotate(270);
                    m.postScale(-1, 1);
                    break;
                default:
                    return bmp;
            }
            Bitmap rotated = Bitmap.createBitmap(
                    bmp, 0, 0, bmp.getWidth(), bmp.getHeight(), m, true);
            return rotated != null ? rotated : bmp;
        } catch (Exception | OutOfMemoryError e) {
            return bmp;
        }
    }

    /**
     * Writes a GPS + timestamp strip onto a copy of the photo.
     * Returns the stamped file, or null on ANY failure (including OOM) so the
     * caller can fall back to the untouched original. The original is never
     * overwritten in place.
     */
    private File stampPhoto(File file, Location fix, Date when) {
        Bitmap decoded = null;
        Bitmap work = null;
        try {
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeFile(file.getAbsolutePath(), bounds);
            if (bounds.outWidth <= 0 || bounds.outHeight <= 0) {
                return null;
            }
            int sample = 1;
            while (Math.max(bounds.outWidth, bounds.outHeight) / sample > STAMP_MAX_SIDE) {
                sample *= 2;
            }
            BitmapFactory.Options opts = new BitmapFactory.Options();
            opts.inSampleSize = sample;
            decoded = BitmapFactory.decodeFile(file.getAbsolutePath(), opts);
            if (decoded == null) {
                return null;
            }
            work = applyExifRotation(file, decoded);
            if (work == decoded) {
                work = decoded.copy(Bitmap.Config.ARGB_8888, true);
            }
            if (work == null) {
                return null;
            }

            int w = work.getWidth();
            int h = work.getHeight();
            Canvas canvas = new Canvas(work);
            Paint bg = new Paint();
            bg.setColor(Color.argb(150, 0, 0, 0));

            float textSize = Math.max(24f, w * 0.030f);
            float padding = textSize * 0.55f;
            float lineGap = textSize * 0.35f;
            float barH = textSize * 2 + lineGap + padding * 2;
            canvas.drawRect(0, h - barH, w, h, bg);

            Paint text = new Paint(Paint.ANTI_ALIAS_FLAG);
            text.setColor(Color.WHITE);
            text.setTextSize(textSize);
            text.setTypeface(Typeface.create(Typeface.DEFAULT, Typeface.BOLD));
            text.setShadowLayer(2f, 0f, 1f, Color.BLACK);

            String line1;
            if (fix != null) {
                String fmt = "%." + STAMP_DECIMALS + "f";
                line1 = String.format(Locale.US, "GPS " + fmt + ", " + fmt,
                        fix.getLatitude(), fix.getLongitude());
                if (fix.hasAccuracy()) {
                    line1 += String.format(Locale.US, " (±%d m)", Math.round(fix.getAccuracy()));
                }
            } else {
                line1 = "GPS unavailable";
            }
            String line2 = new SimpleDateFormat("dd MMM yyyy  HH:mm:ss", Locale.US).format(when);

            float base1 = h - barH + padding + textSize;
            float base2 = base1 + lineGap + textSize;
            canvas.drawText(line1, padding, base1, text);
            canvas.drawText(line2, padding, base2, text);

            File stampedFile = new File(file.getParentFile(),
                    file.getName().replace(".jpg", "-s.jpg"));
            try (FileOutputStream out = new FileOutputStream(stampedFile)) {
                if (!work.compress(Bitmap.CompressFormat.JPEG, 88, out)) {
                    //noinspection ResultOfMethodCallIgnored
                    stampedFile.delete();
                    return null;
                }
            }
            return stampedFile;
        } catch (Throwable t) {
            // Includes OutOfMemoryError — stamping is best-effort by design;
            // the untouched original still uploads.
            return null;
        } finally {
            if (work != null && work != decoded) {
                work.recycle();
            }
            if (decoded != null && !decoded.isRecycled()) {
                decoded.recycle();
            }
        }
    }

    /* ---------------------------------------------------- activity results */

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_GEO && geoCallback != null) {
            // Android 12+ users may grant only approximate (coarse) location —
            // that is still enough for the report pin.
            boolean granted = hasLocationPermission();
            geoCallback.invoke(geoOrigin, granted, false);
            geoCallback = null;
            geoOrigin = null;
        } else if (requestCode == REQ_CAPTURE_GEO && pendingCameraLaunch) {
            pendingCameraLaunch = false;
            if (captureActive) {
                launchCamera();
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);

        if (requestCode == REQ_CAPTURE) {
            captureActive = false;
            pendingCameraLaunch = false;
            final ValueCallback<Uri[]> callback = filePathCallback;
            filePathCallback = null;
            final File file = captureFile;
            captureFile = null;

            boolean usable = file != null && file.exists() && file.length() > 0;
            if (callback == null) {
                // Process was recreated while the camera was open; the form is
                // gone, so attach is impossible — tell the user instead of
                // silently dropping the photo.
                if (file != null) {
                    //noinspection ResultOfMethodCallIgnored
                    file.delete();
                }
                Toast.makeText(this, "Photo taken, but the report form was reloaded. "
                        + "Please take the photo again.", Toast.LENGTH_LONG).show();
                return;
            }
            if (!usable) {
                if (file != null) {
                    //noinspection ResultOfMethodCallIgnored
                    file.delete();
                }
                callback.onReceiveValue(null);
                Toast.makeText(this, "The camera did not return a photo.", Toast.LENGTH_SHORT).show();
                return;
            }

            final Location fix = stampCapture ? resolveCaptureFix() : null;
            final Date when = stampCapture ? captureTime(file, new Date()) : new Date();
            final String iso = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US)
                    .format(when);
            new Thread(() -> {
                File deliver = file;
                if (stampCapture) {
                    File stamped = stampPhoto(file, fix, when);
                    if (stamped != null) {
                        //noinspection ResultOfMethodCallIgnored
                        file.delete();
                        deliver = stamped;
                    }
                }
                final File outFile = deliver;
                Uri uri = FileProvider.getUriForFile(
                        MainActivity.this, "com.binclean.app.fileprovider", outFile);
                final String fixLat = fix == null ? null : String.valueOf(fix.getLatitude());
                final String fixLon = fix == null ? null : String.valueOf(fix.getLongitude());
                final float accuracy = fix != null && fix.hasAccuracy() ? fix.getAccuracy() : -1f;
                runOnUiThread(() -> {
                    callback.onReceiveValue(new Uri[]{uri});
                    if (stampCapture && fix != null) {
                        String js = "(function(){if(window.__bcNativeCapture){"
                                + "window.__bcNativeCapture(" + fixLat + "," + fixLon + ",'"
                                + iso + "'," + accuracy + ");}})()";
                        webView.evaluateJavascript(js, null);
                    }
                });
            }).start();
            return;
        }

        if (requestCode == REQ_FILE) {
            if (filePathCallback == null) {
                return;
            }
            Uri[] result = null;
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    int n = data.getClipData().getItemCount();
                    result = new Uri[n];
                    for (int i = 0; i < n; i++) {
                        result[i] = data.getClipData().getItemAt(i).getUri();
                    }
                } else if (data.getData() != null) {
                    result = new Uri[]{data.getData()};
                }
            }
            filePathCallback.onReceiveValue(result);
            filePathCallback = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
