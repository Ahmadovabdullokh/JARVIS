package com.jarvis.remote;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.UUID;

/**
 * Минимальный RPC-клиент JARVIS для foreground-службы и экрана камеры.
 * Основной экран чата пользуется своим транспортом и не зависит от него.
 */
final class JarvisApi {

    /** HTTP 401/403: токен отклонён; повторять запросы нельзя. */
    static class UnauthorizedException extends IOException {
        UnauthorizedException(String message) {
            super(message);
        }
    }

    private static final String PREFS = "jarvis_remote";
    private static final String KEY_URL = "server_url";
    private static final String KEY_TOKEN = "server_token";

    private JarvisApi() {
    }

    static String base(Context context) {
        SharedPreferences prefs = context.getSharedPreferences(
                PREFS, Context.MODE_PRIVATE);
        String url = prefs.getString(KEY_URL, "").trim();
        while (url.endsWith("/")) {
            url = url.substring(0, url.length() - 1);
        }
        return url;
    }

    static String token(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getString(KEY_TOKEN, "").trim();
    }

    static boolean configured(Context context) {
        return !base(context).isEmpty() && !token(context).isEmpty();
    }

    static JSONObject rpc(Context context, String method, JSONObject payload)
            throws IOException {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty()) {
            throw new IOException("не задан адрес или токен");
        }
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(server + "/rpc")
                    .openConnection();
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(60000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty(
                    "Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("Authorization", "Bearer " + auth);

            JSONObject body = new JSONObject();
            body.put("type", "jarvis_request");
            body.put("id", UUID.randomUUID().toString());
            body.put("method", method);
            body.put("payload", payload == null ? new JSONObject() : payload);

            byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(data.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(data);
            }

            int code = conn.getResponseCode();
            InputStream stream = code >= 400
                    ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(stream);
            if (code == 401 || code == 403) {
                throw new IOException("доступ запрещён");
            }
            JSONObject response;
            try {
                response = new JSONObject(text);
            } catch (Exception error) {
                throw new IOException("некорректный ответ сервера");
            }
            if (!response.optBoolean("ok")) {
                throw new IOException(response.optString(
                        "error", "ошибка JARVIS"));
            }
            JSONObject result = response.optJSONObject("data");
            return result == null ? new JSONObject() : result;
        } catch (org.json.JSONException error) {
            throw new IOException("не удалось собрать запрос");
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    static String readAll(InputStream stream) throws IOException {
        if (stream == null) {
            return "";
        }
        try (InputStream in = stream;
             ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[8192];
            int read;
            while ((read = in.read(buffer)) > 0) {
                out.write(buffer, 0, read);
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    /**
     * Long-poll входящих звонков. Сервер ждёт изменение ревизии до
     * waitSeconds и отвечает сразу, когда звонок создан/изменён.
     */
    static JSONObject callEvents(Context context, long afterRevision,
                                 int waitSeconds) throws IOException {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty()) {
            throw new IOException("не задан адрес или токен");
        }
        HttpURLConnection conn = null;
        try {
            String url = server + "/call/events?after=" + afterRevision
                    + "&wait=" + Math.max(0, Math.min(30, waitSeconds));
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setConnectTimeout(8000);
            conn.setReadTimeout((Math.max(0, Math.min(30, waitSeconds)) + 10)
                    * 1000);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("Authorization", "Bearer " + auth);
            int code = conn.getResponseCode();
            if (code == 401 || code == 403) {
                throw new UnauthorizedException("доступ запрещён");
            }
            if (code != 200) {
                throw new IOException("HTTP " + code);
            }
            String text = readAll(conn.getInputStream());
            JSONObject data = new JSONObject(text);
            if (!data.optBoolean("ok", false)) {
                throw new IOException(data.optString(
                        "error", "ошибка JARVIS"));
            }
            return data;
        } catch (org.json.JSONException error) {
            throw new IOException("некорректный ответ сервера");
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /**
     * Подтверждение действия со звонком: answered/declined/ended/missed.
     *
     * Сервер при неизвестном/уже завершённом звонке отвечает
     * 200 {"ok":true,"call":null} — это валидный ответ, вызывающий
     * проверяет call == null. Сетевые сбои повторяем до 3 раз.
     */
    static JSONObject ackCallDetailed(Context context, String callId,
                                      String action) throws IOException {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty()) {
            throw new UnauthorizedException("не задан адрес или токен");
        }
        if (callId == null || callId.isEmpty()) {
            throw new IOException("не задан id звонка");
        }
        IOException lastError = null;
        for (int attempt = 0; attempt < 3; attempt++) {
            HttpURLConnection conn = null;
            try {
                conn = (HttpURLConnection) new URL(server + "/call/ack")
                        .openConnection();
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(10000);
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty(
                        "Content-Type", "application/json; charset=utf-8");
                conn.setRequestProperty("Authorization", "Bearer " + auth);
                JSONObject body = new JSONObject();
                body.put("call_id", callId);
                body.put("action", action);
                byte[] data = body.toString()
                        .getBytes(StandardCharsets.UTF_8);
                conn.setFixedLengthStreamingMode(data.length);
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(data);
                }
                int code = conn.getResponseCode();
                InputStream stream = code >= 400
                        ? conn.getErrorStream() : conn.getInputStream();
                String text = readAll(stream);
                if (code == 401 || code == 403) {
                    throw new UnauthorizedException("доступ запрещён");
                }
                JSONObject response = null;
                try {
                    response = new JSONObject(text);
                } catch (Exception ignored) {
                }
                if (code >= 200 && code < 300 && response != null
                        && response.optBoolean("ok", false)) {
                    return response;
                }
                String detail = response != null
                        ? response.optString("error", "") : "";
                lastError = new IOException(detail.isEmpty()
                        ? "HTTP " + code : detail);
            } catch (UnauthorizedException authError) {
                throw authError;
            } catch (IOException error) {
                lastError = error;
            } catch (Exception error) {
                lastError = new IOException(error.getMessage() == null
                        ? error.getClass().getSimpleName()
                        : error.getMessage());
            } finally {
                if (conn != null) {
                    conn.disconnect();
                }
            }
            if (attempt < 2) {
                try {
                    Thread.sleep(400L * (attempt + 1));
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
        throw lastError != null ? lastError : new IOException("ack failed");
    }

    static boolean ackCall(Context context, String callId, String action) {
        try {
            ackCallDetailed(context, callId, action);
            return true;
        } catch (Exception error) {
            return false;
        }
    }

    /** Ошибка «звонок уже завершён на сервере» (HTTP 409). */
    static class CallEndedException extends IOException {
        CallEndedException(String message) {
            super(message);
        }
    }

    /**
     * Исходящий звонок с телефона на JARVIS: сервер сразу создаёт
     * отвеченный звонок направления to_pc и возвращает его описание.
     */
    static JSONObject startOutgoingCall(Context context) throws IOException {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty()) {
            throw new IOException("не задан адрес или токен");
        }
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(server + "/call/outgoing")
                    .openConnection();
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(30000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty(
                    "Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("Authorization", "Bearer " + auth);
            byte[] body = "{}".getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(body);
            }
            int code = conn.getResponseCode();
            InputStream stream = code >= 400
                    ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(stream);
            if (code == 401 || code == 403) {
                throw new UnauthorizedException("доступ запрещён");
            }
            JSONObject response;
            try {
                response = new JSONObject(text);
            } catch (Exception error) {
                throw new IOException("некорректный ответ сервера");
            }
            if (code >= 400 || !response.optBoolean("ok", false)) {
                String detail = response.optString("error", "");
                throw new IOException(detail.isEmpty()
                        ? "HTTP " + code : detail);
            }
            return response;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /**
     * Отправляет запись реплики (WAV) в живой звонок и получает ответ
     * JARVIS: распознанный текст, ответ и ссылку на озвучку.
     */
    static JSONObject callTurn(Context context, String callId, byte[] wav)
            throws IOException {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty()) {
            throw new IOException("не задан адрес или токен");
        }
        HttpURLConnection conn = null;
        try {
            String encodedId = URLEncoder.encode(
                    callId == null ? "" : callId, "UTF-8");
            conn = (HttpURLConnection) new URL(
                    server + "/call/turn?call_id=" + encodedId)
                    .openConnection();
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(120000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "audio/wav");
            conn.setRequestProperty("Authorization", "Bearer " + auth);
            conn.setFixedLengthStreamingMode(wav.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(wav);
            }
            int code = conn.getResponseCode();
            InputStream stream = code >= 400
                    ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(stream);
            JSONObject response = null;
            try {
                response = new JSONObject(text);
            } catch (Exception ignored) {
            }
            if (code == 409) {
                throw new CallEndedException("звонок завершён");
            }
            if (code == 401 || code == 403) {
                throw new IOException("доступ запрещён");
            }
            if (code >= 400 || response == null
                    || !response.optBoolean("ok", false)) {
                String detail = response != null
                        ? response.optString("error", "") : "";
                throw new IOException(detail.isEmpty()
                        ? "HTTP " + code : detail);
            }
            return response;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /**
     * Отправляет уже распознанную на телефоне реплику (JSON text) в живой
     * звонок. Не зависит от STT на ПК.
     */
    static JSONObject callTurnText(Context context, String callId, String text)
            throws IOException {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty()) {
            throw new IOException("не задан адрес или токен");
        }
        HttpURLConnection conn = null;
        try {
            String encodedId = URLEncoder.encode(
                    callId == null ? "" : callId, "UTF-8");
            conn = (HttpURLConnection) new URL(
                    server + "/call/turn?call_id=" + encodedId)
                    .openConnection();
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(120000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty(
                    "Content-Type", "application/json; charset=utf-8");
            conn.setRequestProperty("Authorization", "Bearer " + auth);
            JSONObject body = new JSONObject();
            try {
                body.put("call_id", callId == null ? "" : callId);
                body.put("text", text == null ? "" : text);
            } catch (org.json.JSONException error) {
                throw new IOException("не удалось собрать запрос");
            }
            byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(bytes.length);
            try (OutputStream out = conn.getOutputStream()) {
                out.write(bytes);
            }
            int code = conn.getResponseCode();
            InputStream stream = code >= 400
                    ? conn.getErrorStream() : conn.getInputStream();
            String responseText = readAll(stream);
            JSONObject response = null;
            try {
                response = new JSONObject(responseText);
            } catch (Exception ignored) {
            }
            if (code == 409) {
                throw new CallEndedException("звонок завершён");
            }
            if (code == 401 || code == 403) {
                throw new IOException("доступ запрещён");
            }
            if (code >= 400 || response == null
                    || !response.optBoolean("ok", false)) {
                String detail = response != null
                        ? response.optString("error", "") : "";
                throw new IOException(detail.isEmpty()
                        ? "HTTP " + code : detail);
            }
            return response;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /** Скачивает mp3-сообщение звонка (с Bearer-авторизацией). */
    static boolean downloadCallAudio(Context context, String audioUrl,
                                     File dest) {
        String server = base(context);
        String auth = token(context);
        if (server.isEmpty() || auth.isEmpty() || audioUrl == null
                || audioUrl.isEmpty() || dest == null) {
            return false;
        }
        if (!audioUrl.startsWith("/")) {
            audioUrl = "/" + audioUrl;
        }
        HttpURLConnection conn = null;
        File temp = new File(dest.getAbsolutePath() + ".tmp");
        try {
            conn = (HttpURLConnection) new URL(server + audioUrl)
                    .openConnection();
            conn.setConnectTimeout(10000);
            // /call/tts — chunked-поток Edge TTS: длинный ответ может
            // синтезироваться дольше 30 c, не обрываем его раньше.
            conn.setReadTimeout(120000);
            conn.setRequestMethod("GET");
            conn.setRequestProperty("Authorization", "Bearer " + auth);
            if (conn.getResponseCode() != 200) {
                return false;
            }
            File parent = dest.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            try (InputStream in = conn.getInputStream();
                 FileOutputStream out = new FileOutputStream(temp)) {
                byte[] buffer = new byte[8192];
                int read;
                while ((read = in.read(buffer)) > 0) {
                    out.write(buffer, 0, read);
                }
            }
            if (temp.length() <= 0) {
                temp.delete();
                return false;
            }
            if (dest.exists()) {
                dest.delete();
            }
            if (!temp.renameTo(dest)) {
                temp.delete();
                return false;
            }
            return true;
        } catch (Exception error) {
            temp.delete();
            return false;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }
}
