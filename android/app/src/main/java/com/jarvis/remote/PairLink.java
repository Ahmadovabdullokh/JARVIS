package com.jarvis.remote;

import android.net.Uri;

import java.net.URL;
import java.util.regex.Pattern;

/** Разбор ссылок сопряжения: jarvis://pair и http(s)://…?token=… */
final class PairLink {

    static final int URL = 0;
    static final int TOKEN = 1;
    static final int FALLBACK = 2;
    static final int RDV_URL = 3;
    static final int RDV_TOPIC = 4;

    private static final String SCHEME = "jarvis";
    private static final String HOST = "pair";
    private static final Pattern TOPIC = Pattern.compile(
            "[A-Za-z0-9._-]{4,96}");

    private PairLink() {
    }

    static String normalizeBase(String value) {
        String url = value == null ? "" : value.trim();
        while (url.endsWith("/")) {
            url = url.substring(0, url.length() - 1);
        }
        return url;
    }

    static String hostOf(String url) {
        try {
            return new URL(url).getHost();
        } catch (Exception error) {
            return url;
        }
    }

    private static boolean isHttpUrl(String value) {
        return value.startsWith("http://") || value.startsWith("https://");
    }

    /**
     * HTTP без шифрования допустим только для локальной сети (LAN,
     * Tailscale, localhost): публичный адрес должен быть HTTPS.
     */
    static boolean isPrivateHost(String host) {
        String value = host == null ? "" : host.trim().toLowerCase();
        if (value.startsWith("[") && value.endsWith("]")) {
            value = value.substring(1, value.length() - 1);
        }
        if (value.isEmpty()) {
            return false;
        }
        if ("localhost".equals(value) || "::1".equals(value)
                || value.startsWith("127.")
                || value.endsWith(".local")) {
            return true;
        }
        String[] parts = value.split("\\.");
        if (parts.length == 4) {
            try {
                int a = Integer.parseInt(parts[0]);
                int b = Integer.parseInt(parts[1]);
                int c = Integer.parseInt(parts[2]);
                int d = Integer.parseInt(parts[3]);
                if (a < 0 || a > 255 || b < 0 || b > 255
                        || c < 0 || c > 255 || d < 0 || d > 255) {
                    return false;
                }
                return a == 10
                        || a == 127
                        || (a == 192 && b == 168)
                        || (a == 172 && b >= 16 && b <= 31)
                        || (a == 100 && b >= 64 && b <= 127)
                        || (a == 169 && b == 254);
            } catch (NumberFormatException error) {
                return false;
            }
        }
        // Односоставное имя ПК в домашней сети (без точки и порта).
        return !value.contains(".") && !value.contains(":");
    }

    static boolean isAllowedBase(String value) {
        String url = normalizeBase(value);
        if (!isHttpUrl(url)) {
            return false;
        }
        if (url.startsWith("https://")) {
            return true;
        }
        try {
            return isPrivateHost(new URL(url).getHost());
        } catch (Exception error) {
            return false;
        }
    }

    static String[] parse(Uri data) {
        if (data == null
                || !SCHEME.equals(data.getScheme())
                || !HOST.equals(data.getHost())) {
            return null;
        }
        String url = normalizeBase(data.getQueryParameter("url"));
        String token = data.getQueryParameter("token");
        token = token == null ? "" : token.trim();
        if (url.isEmpty() || token.isEmpty() || !isAllowedBase(url)) {
            return null;
        }
        String fallback = normalizeBase(data.getQueryParameter("lan"));
        if (!isAllowedBase(fallback) || fallback.equals(url)) {
            fallback = "";
        }
        String rdvUrl = normalizeBase(data.getQueryParameter("rdvu"));
        String rdvTopic = data.getQueryParameter("rdvt");
        rdvTopic = rdvTopic == null ? "" : rdvTopic.trim();
        if (!isAllowedBase(rdvUrl)
                || !TOPIC.matcher(rdvTopic).matches()) {
            rdvUrl = "";
            rdvTopic = "";
        }
        return new String[]{url, token, fallback, rdvUrl, rdvTopic};
    }

    /**
     * Разбирает ссылку jarvis://pair или веб-ссылку с ?token=
     * (например, из буфера обмена или QR-кода).
     */
    static String[] parseText(String text) {
        String raw = text == null ? "" : text.trim();
        if (raw.isEmpty()) {
            return null;
        }
        Uri uri;
        try {
            uri = Uri.parse(raw);
        } catch (Exception error) {
            return null;
        }
        if (SCHEME.equals(uri.getScheme()) && HOST.equals(uri.getHost())) {
            return parse(uri);
        }
        String scheme = uri.getScheme();
        if (("http".equals(scheme) || "https".equals(scheme))
                && uri.getAuthority() != null) {
            String token = uri.getQueryParameter("token");
            token = token == null ? "" : token.trim();
            String url = normalizeBase(
                    scheme + "://" + uri.getAuthority());
            if (!token.isEmpty() && isAllowedBase(url)) {
                return new String[]{
                        url,
                        token,
                        "",
                        "",
                        "",
                };
            }
        }
        return null;
    }
}
