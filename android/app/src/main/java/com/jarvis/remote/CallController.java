package com.jarvis.remote;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.graphics.drawable.Icon;
import android.media.AudioAttributes;
import android.media.Ringtone;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.Settings;
import android.util.Log;

import org.json.JSONObject;

/**
 * Состояние входящего звонка JARVIS в приложении: рингтон, вибрация,
 * полноэкранное уведомление, синхронизация с сервером (ack) и слушатель
 * для экрана вызова. Работает в процессе вместе с RemoteService.
 */
final class CallController {

    static final String CHANNEL_CALLS = "jarvis_calls";
    static final int NOTIFICATION_ID = 77;
    static final String EXTRA_CALL_ID = "call_id";
    static final String EXTRA_AUTO_ANSWER = "auto_answer";

    interface Listener {
        void onCallState(JSONObject call);
    }

    private static CallController instance;

    private final Context context;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final NotificationManager notifications;
    private JSONObject activeCall;
    private Listener listener;
    private Ringtone ringtone;
    private Vibrator vibrator;
    private boolean ringing = false;

    private final Runnable ringWatch = new Runnable() {
        @Override
        public void run() {
            if (!ringing) {
                return;
            }
            try {
                if (ringtone != null && !ringtone.isPlaying()) {
                    ringtone.play();
                }
            } catch (Exception ignored) {
            }
            handler.postDelayed(this, 2500);
        }
    };

    private CallController(Context context) {
        this.context = context.getApplicationContext();
        this.notifications = (NotificationManager) this.context
                .getSystemService(Context.NOTIFICATION_SERVICE);
    }

    static synchronized CallController get(Context context) {
        if (instance == null) {
            instance = new CallController(context);
        }
        return instance;
    }

    // ------------------------------------------------------------------
    // Слушатель экрана вызова
    // ------------------------------------------------------------------

    void setListener(Listener value) {
        listener = value;
        if (value != null) {
            JSONObject call = activeCall;
            if (call != null) {
                value.onCallState(call);
            }
        }
    }

    void clearListener(Listener value) {
        if (listener == value) {
            listener = null;
        }
    }

    private void notifyListener(JSONObject call) {
        Listener current = listener;
        if (current != null) {
            try {
                current.onCallState(call);
            } catch (Exception ignored) {
            }
        }
    }

    JSONObject activeCall() {
        return activeCall;
    }

    boolean isRinging() {
        return ringing;
    }

    // ------------------------------------------------------------------
    // Синхронизация с сервером
    // ------------------------------------------------------------------

    void onServerCall(final JSONObject call) {
        Runnable task = () -> processServerCall(call);
        if (Looper.myLooper() == Looper.getMainLooper()) {
            task.run();
        } else {
            handler.post(task);
        }
    }

    private void processServerCall(JSONObject call) {
        if (call == null) {
            if (activeCall != null && isActiveState(activeCall)) {
                stopRinging();
                cancelNotification();
                activeCall = null;
                notifyListener(null);
            }
            return;
        }
        String id = call.optString("id", "");
        String state = call.optString("state", "");
        if (id.isEmpty()) {
            return;
        }
        Log.i("JarvisCall", "server call state=" + state + " id=" + id);
        if ("ringing".equals(state)) {
            if (activeCall != null
                    && id.equals(activeCall.optString("id", ""))) {
                String localState = activeCall.optString("state", "");
                if (!"ringing".equals(localState)) {
                    // Локально уже ответили/отклонили — не начинаем
                    // звонить заново из-за запоздавшего long-poll.
                    return;
                }
                activeCall = call;
                notifyListener(call);
                return;
            }
            if (!call.optBoolean("android", true)) {
                return;
            }
            activeCall = call;
            startRinging(call);
            showCallNotification(call);
            launchCallActivity(call);
            notifyListener(call);
            return;
        }
        if ("answered".equals(state)) {
            String direction = call.optString("direction", "to_phone");
            String answeredBy = call.optString("answered_by", "");
            boolean activeMatches = activeCall != null
                    && id.equals(activeCall.optString("id", ""));
            // Исходящий с телефона (to_pc) или восстановленный после
            // перезапуска разговор: сразу открываем экран звонка.
            if (!activeMatches
                    && ("to_pc".equals(direction)
                        || "android".equals(answeredBy))) {
                activeCall = call;
                stopRinging();
                cancelNotification();
                launchCallActivity(call);
                notifyListener(call);
                return;
            }
        }
        if (activeCall == null
                || !id.equals(activeCall.optString("id", ""))) {
            return;
        }
        String localState = activeCall.optString("state", "");
        if ("answered".equals(localState)
                && ("missed".equals(state) || "declined".equals(state))) {
            // Локальный ответ важнее запоздавшего missed/declined:
            // ack мог не дойти, но пользователь уже разговаривает.
            Log.i("JarvisCall",
                    "ignore server " + state + " for locally answered call");
            return;
        }
        // answered / ended / declined / missed
        activeCall = call;
        stopRinging();
        cancelNotification();
        notifyListener(call);
    }

    private static boolean isActiveState(JSONObject call) {
        if (call == null) {
            return false;
        }
        String state = call.optString("state", "");
        return "ringing".equals(state) || "answered".equals(state);
    }

    /** Локальный ответ на звонок (кнопка «Ответить»). */
    JSONObject answer() {
        JSONObject call = activeCall;
        if (call == null) {
            return null;
        }
        String state = call.optString("state", "");
        if ("ringing".equals(state)) {
            Log.i("JarvisCall", "controller.answer local");
            try {
                call.put("state", "answered");
                call.put("answered_by", "android");
            } catch (Exception ignored) {
            }
            activeCall = call;
            stopRinging();
            cancelNotification();
            sendAck(call.optString("id", ""), "answered");
            notifyListener(call);
        }
        return call;
    }

    /** Локальное отклонение входящего звонка. */
    JSONObject decline() {
        JSONObject call = activeCall;
        if (call == null) {
            return null;
        }
        stopRinging();
        cancelNotification();
        if ("ringing".equals(call.optString("state", ""))) {
            try {
                call.put("state", "declined");
            } catch (Exception ignored) {
            }
            sendAck(call.optString("id", ""), "declined");
            notifyListener(call);
        }
        return call;
    }

    /** Завершение разговора (кнопка «Завершить»). */
    JSONObject end() {
        JSONObject call = activeCall;
        if (call == null) {
            return null;
        }
        stopRinging();
        cancelNotification();
        String state = call.optString("state", "");
        if ("ringing".equals(state)) {
            // Отказ на этапе входящего звонка — это declined, а не ended.
            try {
                call.put("state", "declined");
            } catch (Exception ignored) {
            }
            sendAck(call.optString("id", ""), "declined");
            notifyListener(call);
        } else if ("answered".equals(state)) {
            try {
                call.put("state", "ended");
            } catch (Exception ignored) {
            }
            sendAck(call.optString("id", ""), "ended");
            notifyListener(call);
        }
        return call;
    }

    void declineFromNotification(String callId) {
        JSONObject call = activeCall;
        if (call == null) {
            return;
        }
        if (callId != null && !callId.isEmpty()
                && !callId.equals(call.optString("id", ""))) {
            return;
        }
        decline();
    }

    private void sendAck(final String callId, final String action) {
        if (callId == null || callId.isEmpty()) {
            return;
        }
        Thread thread = new Thread(() -> {
            try {
                JSONObject response = JarvisApi.ackCallDetailed(
                        context, callId, action);
                JSONObject serverCall = response.optJSONObject("call");
                if (serverCall == null) {
                    // Сервер уже не знает этот звонок (рестарт/истёк):
                    // не оставляем экран звонка висеть в активном состоянии.
                    handler.post(() -> {
                        JSONObject active = activeCall;
                        if (active != null
                                && callId.equals(active.optString("id", ""))) {
                            stopRinging();
                            cancelNotification();
                            activeCall = null;
                            notifyListener(null);
                        }
                    });
                }
            } catch (JarvisApi.UnauthorizedException authError) {
                Log.w("JarvisCall", "ack unauthorized");
            } catch (Exception error) {
                Log.w("JarvisCall", "ack failed: " + error.getMessage());
            }
        }, "JARVIS-CallAck");
        thread.setDaemon(true);
        thread.start();
    }

    // ------------------------------------------------------------------
    // Рингтон и вибрация
    // ------------------------------------------------------------------

    private void startRinging(JSONObject call) {
        stopRinging();
        ringing = true;
        try {
            Uri uri = RingtoneManager.getDefaultUri(
                    RingtoneManager.TYPE_RINGTONE);
            if (uri == null) {
                uri = RingtoneManager.getDefaultUri(
                        RingtoneManager.TYPE_ALARM);
            }
            if (uri != null) {
                ringtone = RingtoneManager.getRingtone(context, uri);
            }
            if (ringtone != null) {
                ringtone.setAudioAttributes(new AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                        .setContentType(
                                AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build());
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    ringtone.setLooping(true);
                }
                ringtone.play();
            }
        } catch (Exception error) {
            ringtone = null;
        }
        handler.removeCallbacks(ringWatch);
        handler.postDelayed(ringWatch, 2500);

        if (call.optBoolean("vibrate", true)) {
            try {
                vibrator = (Vibrator) context.getSystemService(
                        Context.VIBRATOR_SERVICE);
                if (vibrator != null && vibrator.hasVibrator()) {
                    long[] pattern = {0, 750, 650, 750, 1300};
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        vibrator.vibrate(VibrationEffect.createWaveform(
                                pattern, 0));
                    } else {
                        vibrator.vibrate(pattern, 0);
                    }
                }
            } catch (Exception ignored) {
            }
        }
    }

    private void stopRinging() {
        ringing = false;
        handler.removeCallbacks(ringWatch);
        if (ringtone != null) {
            try {
                ringtone.stop();
            } catch (Exception ignored) {
            }
            ringtone = null;
        }
        if (vibrator != null) {
            try {
                vibrator.cancel();
            } catch (Exception ignored) {
            }
            vibrator = null;
        }
    }

    // ------------------------------------------------------------------
    // Уведомление и запуск экрана вызова
    // ------------------------------------------------------------------

    void ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O
                || notifications == null) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_CALLS,
                "JARVIS звонки",
                NotificationManager.IMPORTANCE_HIGH);
        channel.setDescription("Входящие звонки-уведомления JARVIS");
        channel.setSound(null, null);
        channel.enableVibration(false);
        channel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
        notifications.createNotificationChannel(channel);
    }

    private static String callerName(JSONObject call) {
        JSONObject character = call == null ? null
                : call.optJSONObject("character");
        String name = character == null ? "" : character.optString("name", "");
        if (name.isEmpty()) {
            name = "JARVIS";
        }
        return name;
    }

    private static String characterId(JSONObject call) {
        JSONObject character = call == null ? null
                : call.optJSONObject("character");
        String id = character == null ? "" : character.optString("id", "");
        return id.isEmpty() ? "jarvis" : id;
    }

    private boolean canPostNotifications() {
        if (Build.VERSION.SDK_INT < 33) {
            return true;
        }
        return context.checkSelfPermission(
                "android.permission.POST_NOTIFICATIONS")
                == android.content.pm.PackageManager.PERMISSION_GRANTED;
    }

    private void showCallNotification(JSONObject call) {
        if (notifications == null || !canPostNotifications()) {
            // Без POST_NOTIFICATIONS (Android 13+) система не покажет
            // ни heads-up, ни full-screen intent — останется только
            // прямой запуск экрана вызова из launchCallActivity().
            Log.i("JarvisCall", "notification permission missing");
            return;
        }
        ensureChannel();
        String id = call.optString("id", "");
        Intent open = new Intent(context, IncomingCallActivity.class);
        open.putExtra(EXTRA_CALL_ID, id);
        open.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_SINGLE_TOP
                | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT
                | PendingIntent.FLAG_IMMUTABLE;
        PendingIntent openPending = PendingIntent.getActivity(
                context, 10, open, flags);

        Intent answer = new Intent(context, IncomingCallActivity.class);
        answer.putExtra(EXTRA_CALL_ID, id);
        answer.putExtra(EXTRA_AUTO_ANSWER, true);
        answer.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_SINGLE_TOP
                | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent answerPending = PendingIntent.getActivity(
                context, 11, answer, flags);

        Intent decline = new Intent(context, RemoteService.class);
        decline.setAction(RemoteService.ACTION_CALL_DECLINE);
        decline.putExtra(EXTRA_CALL_ID, id);
        PendingIntent declinePending = PendingIntent.getService(
                context, 12, decline, flags);

        String caller = callerName(call);
        String taskTitle = call.optString("title", "");
        Notification.Builder builder =
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                        ? new Notification.Builder(context, CHANNEL_CALLS)
                        : new Notification.Builder(context);
        builder.setSmallIcon(android.R.drawable.ic_menu_call)
                .setContentTitle(caller)
                .setContentText("Входящий звонок…")
                .setContentIntent(openPending)
                .setFullScreenIntent(openPending, true)
                .setCategory(Notification.CATEGORY_CALL)
                .setPriority(Notification.PRIORITY_MAX)
                .setOngoing(true)
                .setAutoCancel(false)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setColor(gold(characterId(call)));
        if (!taskTitle.isEmpty()) {
            builder.setSubText(taskTitle);
        }
        builder.addAction(new Notification.Action.Builder(
                Icon.createWithResource(
                        context, android.R.drawable.ic_menu_call),
                "Ответить",
                answerPending).build());
        builder.addAction(new Notification.Action.Builder(
                Icon.createWithResource(
                        context, android.R.drawable.ic_menu_close_clear_cancel),
                "Отклонить",
                declinePending).build());
        try {
            notifications.notify(NOTIFICATION_ID, builder.build());
        } catch (Exception ignored) {
        }
    }

    private void launchCallActivity(JSONObject call) {
        try {
            Intent intent = new Intent(context, IncomingCallActivity.class);
            intent.putExtra(EXTRA_CALL_ID, call.optString("id", ""));
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                    | Intent.FLAG_ACTIVITY_SINGLE_TOP
                    | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            context.startActivity(intent);
        } catch (Exception ignored) {
            // Android 10+ может запретить старт из фона — тогда сработает
            // full-screen intent уведомления или пользователь нажмёт
            // «Ответить» в heads-up уведомлении.
        }
    }

    private void cancelNotification() {
        if (notifications == null) {
            return;
        }
        try {
            notifications.cancel(NOTIFICATION_ID);
        } catch (Exception ignored) {
        }
    }

    void shutdown() {
        stopRinging();
        cancelNotification();
        activeCall = null;
    }

    // ------------------------------------------------------------------
    // Палитра и настройки разрешений
    // ------------------------------------------------------------------

    static int bgTop(String characterId) {
        if ("sakura".equals(characterId)) {
            return 0xFF160813;
        }
        if ("kira".equals(characterId)) {
            return 0xFF070B1A;
        }
        return 0xFF0A0405;
    }

    static int bgBottom(String characterId) {
        if ("sakura".equals(characterId)) {
            return 0xFF3D1A3C;
        }
        if ("kira".equals(characterId)) {
            return 0xFF232F5C;
        }
        return 0xFF2A1315;
    }

    static int accent(String characterId) {
        if ("sakura".equals(characterId)) {
            return 0xFFFF5C9A;
        }
        if ("kira".equals(characterId)) {
            return 0xFF7C5CFF;
        }
        return 0xFFFF3B2F;
    }

    static int gold(String characterId) {
        if ("sakura".equals(characterId)) {
            return 0xFFFFC9E0;
        }
        if ("kira".equals(characterId)) {
            return 0xFF7FE0FF;
        }
        return 0xFFFFC94D;
    }

    static int soft(String characterId) {
        if ("sakura".equals(characterId)) {
            return 0xFFFFA8C9;
        }
        if ("kira".equals(characterId)) {
            return 0xFFB7A4FF;
        }
        return 0xFFFF8B7E;
    }

    /**
     * Открывает системные настройки, нужные для звонков: отключение
     * экономии батареи (чтобы long-poll не замораживался), полноэкранные
     * уведомления (Android 14+) и обычные уведомления.
     */
    static void openCallSettings(Activity activity) {
        try {
            android.os.PowerManager power = (android.os.PowerManager)
                    activity.getSystemService(Context.POWER_SERVICE);
            if (power != null
                    && !power.isIgnoringBatteryOptimizations(
                            activity.getPackageName())) {
                try {
                    Intent intent = new Intent(
                            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                            Uri.parse("package:" + activity.getPackageName()));
                    activity.startActivity(intent);
                    return;
                } catch (Exception ignored) {
                }
            }
        } catch (Exception ignored) {
        }
        if (Build.VERSION.SDK_INT >= 34) {
            NotificationManager manager =
                    (NotificationManager) activity.getSystemService(
                            Context.NOTIFICATION_SERVICE);
            if (manager != null && !manager.canUseFullScreenIntent()) {
                try {
                    Intent intent = new Intent(
                            Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT,
                            Uri.parse("package:" + activity.getPackageName()));
                    activity.startActivity(intent);
                    return;
                } catch (Exception ignored) {
                }
            }
        }
        try {
            Intent intent = new Intent(
                    Settings.ACTION_APP_NOTIFICATION_SETTINGS);
            intent.putExtra(
                    Settings.EXTRA_APP_PACKAGE, activity.getPackageName());
            activity.startActivity(intent);
        } catch (Exception ignored) {
        }
    }

    static String callerNameFor(JSONObject call) {
        return callerName(call);
    }

    static String characterIdFor(JSONObject call) {
        return characterId(call);
    }
}
