package com.jarvis.remote;

import android.Manifest;
import android.animation.ObjectAnimator;
import android.animation.PropertyValuesHolder;
import android.animation.ValueAnimator;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.animation.AccelerateDecelerateInterpolator;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Locale;

/**
 * Полноэкранный звонок с JARVIS: входящий (с ПК) и исходящий (с телефона).
 * После ответа звонок становится живым разговором: экран слушает речь
 * (VAD по громкости), отправляет реплику на POST /call/turn, озвучивает
 * ответ голосом персонажа и снова слушает. Кнопки «Динамик» и «Завершить»
 * остаются на экране.
 */
public class IncomingCallActivity extends Activity implements CallController.Listener {

    private static final int COLOR_ANSWER = 0xFF22C55E;
    private static final int COLOR_DECLINE = 0xFFEF4444;
    private static final int COLOR_LABEL = 0xFFE9E4F2;
    private static final int COLOR_TRANSLUCENT = 0x24FFFFFF;
    private static final int COLOR_TRANSLUCENT_STROKE = 0x55FFFFFF;
    private static final int REQ_AUDIO = 2001;

    private static final int SAMPLE_RATE = 16000;
    private static final int FRAME_SAMPLES = 320; // 20 мс при 16 кГц
    // Системный распознаватель речи пищит при старте и остановке
    // прослушивания. На время распознавания глушим потоки, через которые
    // OEM/Google проигрывают этот звук, и возвращаем громкость перед TTS.
    private static final int[] RECOGNIZER_MUTE_STREAMS = {
            AudioManager.STREAM_MUSIC,
            AudioManager.STREAM_SYSTEM,
            AudioManager.STREAM_NOTIFICATION,
    };
    private static final long RECOGNIZER_MUTE_GUARD_MS = 30000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Object audioLock = new Object();

    private CallController controller;
    private JSONObject call;
    private LinearLayout root;
    private TextView topLabel;
    private FrameLayout avatarWrap;
    private View pulseView;
    private TextView avatarView;
    private TextView callerName;
    private TextView statusText;
    private TextView timerText;
    private TextView messageText;
    private TextView heardText;
    private LinearLayout answerActions;
    private LinearLayout incallActions;

    private ObjectAnimator pulseAnimator;
    private AudioManager audioManager;
    private MediaPlayer mediaPlayer;
    private TextToSpeech tts;
    private boolean speakerOn = true;

    private String currentCallId = "";
    private String lastCharacterId = "";
    private boolean sessionStarted = false;
    private boolean messageStarted = false;
    private boolean localAnswered = false;
    private boolean localDeclined = false;
    private volatile boolean finishing = false;
    private boolean timerRunning = false;
    private long connectedAt = 0L;
    private int audioRetryCount = 0;
    private long audioWaitStartedAt = 0L;
    private Runnable audioRetryRunnable;
    private static final long AUDIO_WAIT_MS = 20_000L;

    // Живой разговор
    private volatile boolean callActive = false;
    private volatile int liveGeneration = 0;
    private AudioRecord audioRecord;
    private Thread recordThread;
    private Runnable nextListenRunnable;
    private boolean audioPermissionRequested = false;
    private int ttsSeq = 0;
    private int mediaSeq = 0;
    private SpeechRecognizer speechRecognizer;
    private boolean recognizerListening = false;
    private int recognizerFailures = 0;
    private boolean recognizerSoundsMuted = false;
    private Runnable recognizerSoundGuard;
    private final java.util.List<Integer> mutedStreamsByUs = new ArrayList<>();

    private final Runnable timerRunnable = new Runnable() {
        @Override
        public void run() {
            if (!timerRunning) {
                return;
            }
            long elapsed = Math.max(
                    0L,
                    (SystemClock.elapsedRealtime() - connectedAt) / 1000L);
            long minutes = elapsed / 60L;
            long seconds = elapsed % 60L;
            timerText.setText(String.format(
                    Locale.US, "%02d:%02d", minutes, seconds));
            handler.postDelayed(this, 500);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        configureWindow();
        controller = CallController.get(this);
        JSONObject active = controller.activeCall();
        if (active == null) {
            finish();
            return;
        }
        Intent intent = getIntent();
        String expectedId = intent == null ? ""
                : intent.getStringExtra(CallController.EXTRA_CALL_ID);
        if (expectedId != null && !expectedId.isEmpty()
                && !expectedId.equals(active.optString("id", ""))) {
            // Уведомление от старого звонка, пока активен другой.
            finish();
            return;
        }
        buildUi();
        controller.setListener(this);
        if (intent != null
                && intent.getBooleanExtra(CallController.EXTRA_AUTO_ANSWER, false)
                && "ringing".equals(active.optString("state", ""))) {
            Log.i("JarvisCall", "auto_answer extra in onCreate");
            localAnswered = true;
            controller.answer();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (controller == null) {
            controller = CallController.get(this);
        }
        JSONObject active = controller.activeCall();
        if (active == null) {
            finish();
            return;
        }
        String expectedId = intent == null ? ""
                : intent.getStringExtra(CallController.EXTRA_CALL_ID);
        if (expectedId != null && !expectedId.isEmpty()
                && !expectedId.equals(active.optString("id", ""))) {
            return;
        }
        if (intent != null
                && intent.getBooleanExtra(CallController.EXTRA_AUTO_ANSWER, false)
                && "ringing".equals(active.optString("state", ""))) {
            Log.i("JarvisCall", "auto_answer extra in onNewIntent");
            localAnswered = true;
            controller.answer();
        } else {
            renderCall(active);
        }
    }

    private void configureWindow() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        } else {
            getWindow().addFlags(
                    WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                            | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                            | WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD);
        }
        getWindow().addFlags(
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable oval(int fill, Integer stroke) {
        GradientDrawable shape = new GradientDrawable();
        shape.setShape(GradientDrawable.OVAL);
        shape.setColor(fill);
        if (stroke != null) {
            shape.setStroke(dp(2), stroke);
        }
        return shape;
    }

    private void buildUi() {
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(24), dp(28), dp(24), dp(28));

        topLabel = new TextView(this);
        topLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        topLabel.setLetterSpacing(0.28f);
        topLabel.setGravity(Gravity.CENTER);
        topLabel.setTypeface(Typeface.create(
                "sans-serif-medium", Typeface.NORMAL));
        root.addView(topLabel);

        avatarWrap = new FrameLayout(this);
        LinearLayout.LayoutParams wrapParams = new LinearLayout.LayoutParams(
                dp(200), dp(200));
        wrapParams.topMargin = dp(34);
        root.addView(avatarWrap, wrapParams);

        pulseView = new View(this);
        FrameLayout.LayoutParams pulseParams = new FrameLayout.LayoutParams(
                dp(172), dp(172));
        pulseParams.gravity = Gravity.CENTER;
        avatarWrap.addView(pulseView, pulseParams);

        avatarView = new TextView(this);
        avatarView.setGravity(Gravity.CENTER);
        avatarView.setTextColor(Color.WHITE);
        avatarView.setTypeface(Typeface.create(
                "sans-serif-medium", Typeface.NORMAL));
        avatarView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 42);
        FrameLayout.LayoutParams avatarParams = new FrameLayout.LayoutParams(
                dp(122), dp(122));
        avatarParams.gravity = Gravity.CENTER;
        avatarView.setElevation(dp(10));
        avatarWrap.addView(avatarView, avatarParams);

        callerName = new TextView(this);
        callerName.setGravity(Gravity.CENTER);
        callerName.setTypeface(Typeface.create(
                "sans-serif-light", Typeface.NORMAL));
        callerName.setTextSize(TypedValue.COMPLEX_UNIT_SP, 32);
        callerName.setLetterSpacing(0.04f);
        LinearLayout.LayoutParams nameParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        nameParams.topMargin = dp(14);
        root.addView(callerName, nameParams);

        statusText = new TextView(this);
        statusText.setGravity(Gravity.CENTER);
        statusText.setTypeface(Typeface.create(
                "sans-serif", Typeface.NORMAL));
        statusText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        LinearLayout.LayoutParams statusParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        statusParams.topMargin = dp(8);
        root.addView(statusText, statusParams);

        timerText = new TextView(this);
        timerText.setGravity(Gravity.CENTER);
        timerText.setTypeface(Typeface.create("monospace", Typeface.NORMAL));
        timerText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        timerText.setVisibility(View.GONE);
        LinearLayout.LayoutParams timerParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        timerParams.topMargin = dp(6);
        root.addView(timerText, timerParams);

        messageText = new TextView(this);
        messageText.setGravity(Gravity.CENTER);
        messageText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        messageText.setLineSpacing(dp(3), 1.0f);
        messageText.setMaxLines(6);
        messageText.setVisibility(View.GONE);
        messageText.setPadding(dp(8), 0, dp(8), 0);
        LinearLayout.LayoutParams msgParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        msgParams.topMargin = dp(14);
        root.addView(messageText, msgParams);

        heardText = new TextView(this);
        heardText.setGravity(Gravity.CENTER);
        heardText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        heardText.setMaxLines(3);
        heardText.setVisibility(View.GONE);
        heardText.setPadding(dp(8), 0, dp(8), 0);
        LinearLayout.LayoutParams heardParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        heardParams.topMargin = dp(8);
        root.addView(heardText, heardParams);

        View spacer = new View(this);
        root.addView(spacer, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        answerActions = new LinearLayout(this);
        answerActions.setOrientation(LinearLayout.HORIZONTAL);
        answerActions.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams actionsParams =
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT);
        actionsParams.bottomMargin = dp(14);
        root.addView(answerActions, actionsParams);

        LinearLayout declineBtn = makeActionButton(
                "✕", "Отклонить", COLOR_DECLINE,
                COLOR_TRANSLUCENT_STROKE, v -> {
                    if (finishing || localDeclined) {
                        return;
                    }
                    localDeclined = true;
                    controller.decline();
                });
        answerActions.addView(declineBtn,
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.WRAP_CONTENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        LinearLayout answerBtn = makeActionButton(
                "📞", "Ответить", COLOR_ANSWER,
                COLOR_TRANSLUCENT_STROKE, v -> {
                    if (finishing) {
                        return;
                    }
                    if ("ringing".equals(call == null ? ""
                            : call.optString("state", ""))) {
                        Log.i("JarvisCall", "answer button clicked");
                        localAnswered = true;
                        controller.answer();
                    }
                });
        answerActions.addView(answerBtn,
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.WRAP_CONTENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        incallActions = new LinearLayout(this);
        incallActions.setOrientation(LinearLayout.HORIZONTAL);
        incallActions.setGravity(Gravity.CENTER);
        incallActions.setVisibility(View.GONE);
        LinearLayout.LayoutParams incallParams =
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT);
        incallParams.bottomMargin = dp(14);
        root.addView(incallActions, incallParams);

        LinearLayout speakerBtn = makeActionButton(
                "🔊", "Динамик", COLOR_TRANSLUCENT,
                COLOR_TRANSLUCENT_STROKE, v -> toggleSpeaker());
        incallActions.addView(speakerBtn,
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.WRAP_CONTENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        LinearLayout endBtn = makeActionButton(
                "✕", "Завершить", COLOR_DECLINE,
                COLOR_TRANSLUCENT_STROKE, v -> {
                    if (!finishing) {
                        controller.end();
                    }
                });
        incallActions.addView(endBtn,
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.WRAP_CONTENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        setContentView(root);
        applyTheme("jarvis");
    }

    private LinearLayout makeActionButton(String symbol, String label,
                                          int fill, int stroke,
                                          View.OnClickListener listener) {
        LinearLayout wrapper = new LinearLayout(this);
        wrapper.setOrientation(LinearLayout.VERTICAL);
        wrapper.setGravity(Gravity.CENTER_HORIZONTAL);
        wrapper.setPadding(dp(6), dp(6), dp(6), dp(6));

        TextView circle = new TextView(this);
        circle.setText(symbol);
        circle.setTextColor(Color.WHITE);
        circle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 28);
        circle.setGravity(Gravity.CENTER);
        GradientDrawable shape = new GradientDrawable();
        shape.setShape(GradientDrawable.OVAL);
        shape.setColor(fill);
        shape.setStroke(dp(1), stroke);
        circle.setBackground(shape);
        circle.setElevation(dp(4));
        wrapper.addView(circle, new LinearLayout.LayoutParams(dp(74), dp(74)));

        TextView text = new TextView(this);
        text.setText(label);
        text.setTextColor(COLOR_LABEL);
        text.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        text.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams textParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        textParams.topMargin = dp(10);
        wrapper.addView(text, textParams);

        wrapper.setClickable(true);
        wrapper.setFocusable(true);
        wrapper.setBackgroundColor(Color.TRANSPARENT);
        wrapper.setOnClickListener(listener);
        circle.setOnClickListener(listener);
        text.setOnClickListener(listener);
        return wrapper;
    }

    private void applyTheme(String characterId) {
        if (characterId == null || characterId.isEmpty()) {
            characterId = "jarvis";
        }
        lastCharacterId = characterId;
        int top = CallController.bgTop(characterId);
        int bottom = CallController.bgBottom(characterId);
        int accent = CallController.accent(characterId);
        int gold = CallController.gold(characterId);
        int soft = CallController.soft(characterId);

        GradientDrawable background = new GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM,
                new int[]{top, bottom});
        root.setBackground(background);
        topLabel.setTextColor(gold);
        callerName.setTextColor(0xFFFFFFFF);
        statusText.setTextColor(soft);
        timerText.setTextColor(gold);
        messageText.setTextColor(0xFFF3EAF8);
        heardText.setTextColor(soft);
        GradientDrawable avatarBg = new GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                new int[]{accent, bottom});
        avatarBg.setShape(GradientDrawable.OVAL);
        avatarView.setBackground(avatarBg);
        pulseView.setBackground(ovalColor(accent, soft));
        applySystemBarColors(bottom);
    }

    private GradientDrawable ovalColor(int fill, int stroke) {
        GradientDrawable shape = new GradientDrawable();
        shape.setShape(GradientDrawable.OVAL);
        shape.setColor(Color.TRANSPARENT);
        shape.setStroke(dp(2), stroke);
        return shape;
    }

    private void applySystemBarColors(int color) {
        try {
            getWindow().setStatusBarColor(Color.TRANSPARENT);
            getWindow().setNavigationBarColor(color);
        } catch (Exception ignored) {
        }
    }

    // ------------------------------------------------------------------
    // Состояние звонка
    // ------------------------------------------------------------------

    @Override
    public void onCallState(final JSONObject state) {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            runOnUiThread(() -> renderCall(state));
        } else {
            renderCall(state);
        }
    }

    private void renderCall(JSONObject state) {
        if (finishing) {
            return;
        }
        if (state == null) {
            finish();
            return;
        }
        String id = state.optString("id", "");
        if (!id.isEmpty() && !id.equals(currentCallId)) {
            currentCallId = id;
            localAnswered = false;
            localDeclined = false;
            sessionStarted = false;
            messageStarted = false;
            audioRetryCount = 0;
            audioWaitStartedAt = 0L;
            callActive = false;
            stopListening();
            stopTimer();
            stopPulse();
            stopAudio();
            timerText.setVisibility(View.GONE);
            timerText.setText("00:00");
            heardText.setVisibility(View.GONE);
            messageText.setVisibility(View.GONE);
            messageText.setText("");
        }
        call = state;

        JSONObject character = state.optJSONObject("character");
        String name = character != null
                ? character.optString("name", "JARVIS") : "JARVIS";
        String characterId = character != null
                ? character.optString("id", "jarvis") : "jarvis";
        JSONObject ui = character != null
                ? character.optJSONObject("ui") : null;
        String brand = ui != null
                ? ui.optString("brand", name) : name;
        if (!characterId.equals(lastCharacterId)) {
            applyTheme(characterId);
        }
        topLabel.setText(brand);
        callerName.setText(name);
        String letter = name.isEmpty()
                ? "J" : name.substring(0, 1).toUpperCase(Locale.ROOT);
        avatarView.setText(letter);

        String callState = state.optString("state", "ringing");
        Log.i("JarvisCall", "render state=" + callState
                + " by=" + state.optString("answered_by", "")
                + " direction=" + state.optString("direction", "")
                + " localAnswered=" + localAnswered);
        if ("ringing".equals(callState)) {
            if (sessionStarted) {
                return;
            }
            statusText.setText("Входящий звонок…");
            timerText.setVisibility(View.GONE);
            messageText.setVisibility(View.GONE);
            heardText.setVisibility(View.GONE);
            answerActions.setVisibility(View.VISIBLE);
            incallActions.setVisibility(View.GONE);
            startPulse();
            return;
        }

        if ("answered".equals(callState)) {
            String by = state.optString("answered_by", "");
            String direction = state.optString("direction", "to_phone");
            boolean answeredHere = localAnswered
                    || "android".equals(by)
                    || "to_pc".equals(direction);
            if (!answeredHere) {
                finishWithMessage("Звонок принят на ПК", 1200);
                return;
            }
            if (!sessionStarted) {
                startSession(state);
            }
            maybeStartMessage(state);
            return;
        }

        // ended / declined / missed
        String message;
        if ("declined".equals(callState)) {
            message = "Звонок отклонён";
        } else if ("missed".equals(callState)) {
            message = "Пропущенный звонок";
        } else {
            message = "Звонок завершён";
        }
        finishWithMessage(message, 800);
    }

    private void startSession(JSONObject state) {
        sessionStarted = true;
        callActive = true;
        stopPulse();
        answerActions.setVisibility(View.GONE);
        incallActions.setVisibility(View.VISIBLE);
        statusText.setText("Соединение…");
        timerText.setVisibility(View.VISIBLE);
        String text = state.optString("text", "");
        if (!text.isEmpty()) {
            messageText.setText(text);
            messageText.setVisibility(View.VISIBLE);
        }
        connectedAt = SystemClock.elapsedRealtime();
        timerRunning = true;
        handler.removeCallbacks(timerRunnable);
        timerRunnable.run();
        enableSpeaker(true);
    }

    private void enableSpeaker(boolean enabled) {
        try {
            if (audioManager == null) {
                audioManager = (AudioManager) getSystemService(
                        Context.AUDIO_SERVICE);
            }
            if (audioManager == null) {
                return;
            }
            audioManager.setMode(AudioManager.MODE_IN_COMMUNICATION);
            speakerOn = enabled;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                if (enabled) {
                    AudioDeviceInfo speaker = findBuiltinSpeaker();
                    if (speaker != null
                            && audioManager.setCommunicationDevice(speaker)) {
                        return;
                    }
                } else {
                    audioManager.clearCommunicationDevice();
                }
            }
            audioManager.setSpeakerphoneOn(enabled);
        } catch (Exception ignored) {
        }
    }

    private AudioDeviceInfo findBuiltinSpeaker() {
        try {
            AudioManager manager = audioManager();
            if (manager == null) {
                return null;
            }
            for (AudioDeviceInfo device : manager.getDevices(
                    AudioManager.GET_DEVICES_OUTPUTS)) {
                if (device.getType()
                        == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER) {
                    return device;
                }
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private void resetCallAudioRoute() {
        try {
            if (audioManager == null) {
                return;
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                audioManager.clearCommunicationDevice();
            }
            audioManager.setSpeakerphoneOn(false);
            audioManager.setMode(AudioManager.MODE_NORMAL);
        } catch (Exception ignored) {
        }
    }

    private AudioManager audioManager() {
        if (audioManager == null) {
            audioManager = (AudioManager) getSystemService(
                    Context.AUDIO_SERVICE);
        }
        return audioManager;
    }

    private void muteRecognizerSounds() {
        AudioManager manager = audioManager();
        if (manager == null || recognizerSoundsMuted) {
            return;
        }
        mutedStreamsByUs.clear();
        for (int stream : RECOGNIZER_MUTE_STREAMS) {
            try {
                if (!manager.isStreamMute(stream)) {
                    manager.adjustStreamVolume(
                            stream, AudioManager.ADJUST_MUTE, 0);
                    mutedStreamsByUs.add(stream);
                }
            } catch (Exception ignored) {
            }
        }
        recognizerSoundsMuted = true;
        if (recognizerSoundGuard != null) {
            handler.removeCallbacks(recognizerSoundGuard);
        }
        recognizerSoundGuard = () -> {
            recognizerSoundGuard = null;
            restoreRecognizerSounds();
        };
        handler.postDelayed(
                recognizerSoundGuard, RECOGNIZER_MUTE_GUARD_MS);
    }

    private void restoreRecognizerSounds() {
        if (recognizerSoundGuard != null) {
            handler.removeCallbacks(recognizerSoundGuard);
            recognizerSoundGuard = null;
        }
        if (!recognizerSoundsMuted) {
            return;
        }
        recognizerSoundsMuted = false;
        AudioManager manager = audioManager();
        try {
            if (manager != null) {
                for (int stream : mutedStreamsByUs) {
                    try {
                        manager.adjustStreamVolume(
                                stream, AudioManager.ADJUST_UNMUTE, 0);
                    } catch (Exception ignored) {
                    }
                }
            }
        } finally {
            mutedStreamsByUs.clear();
        }
    }

    private void toggleSpeaker() {
        speakerOn = !speakerOn;
        enableSpeaker(speakerOn);
    }

    private void stopTimer() {
        timerRunning = false;
        handler.removeCallbacks(timerRunnable);
    }

    private void startPulse() {
        stopPulse();
        pulseView.setVisibility(View.VISIBLE);
        pulseAnimator = ObjectAnimator.ofPropertyValuesHolder(
                pulseView,
                PropertyValuesHolder.ofFloat(View.SCALE_X, 0.86f, 1.12f),
                PropertyValuesHolder.ofFloat(View.SCALE_Y, 0.86f, 1.12f),
                PropertyValuesHolder.ofFloat(View.ALPHA, 0.9f, 0.15f));
        pulseAnimator.setDuration(1100);
        pulseAnimator.setRepeatCount(ValueAnimator.INFINITE);
        pulseAnimator.setRepeatMode(ValueAnimator.REVERSE);
        pulseAnimator.setInterpolator(new AccelerateDecelerateInterpolator());
        pulseAnimator.start();
    }

    private void stopPulse() {
        if (pulseAnimator != null) {
            try {
                pulseAnimator.cancel();
            } catch (Exception ignored) {
            }
            pulseAnimator = null;
        }
        if (pulseView != null) {
            pulseView.setScaleX(1f);
            pulseView.setScaleY(1f);
            pulseView.setAlpha(1f);
            pulseView.setVisibility(View.GONE);
        }
    }

    private void finishWithMessage(String message, long delayMs) {
        if (finishing) {
            return;
        }
        finishing = true;
        callActive = false;
        if (nextListenRunnable != null) {
            handler.removeCallbacks(nextListenRunnable);
            nextListenRunnable = null;
        }
        stopListening();
        statusText.setText(message);
        timerText.setVisibility(View.GONE);
        answerActions.setVisibility(View.GONE);
        incallActions.setVisibility(View.GONE);
        stopPulse();
        stopTimer();
        stopAudio();
        handler.postDelayed(() -> {
            if (!isFinishing()) {
                finish();
            }
        }, Math.max(0L, delayMs));
    }

    // ------------------------------------------------------------------
    // Первое сообщение звонка: Edge MP3 или системный TTS
    // ------------------------------------------------------------------

    private void maybeStartMessage(JSONObject state) {
        if (messageStarted || finishing || !callActive) {
            return;
        }
        String text = state.optString("text", "").trim();
        if (text.isEmpty()) {
            messageStarted = true;
            scheduleListening(200);
            return;
        }
        String audioUrl = state.optString("audio_url", "");
        boolean audioReady = state.optBoolean("audio_ready", false);
        if (audioReady && !audioUrl.isEmpty()) {
            messageStarted = true;
            startAudioDownload(audioUrl, text);
            return;
        }
        long now = SystemClock.elapsedRealtime();
        if (audioWaitStartedAt == 0L) {
            audioWaitStartedAt = now;
        }
        if (now - audioWaitStartedAt < AUDIO_WAIT_MS) {
            audioRetryCount++;
            if (audioRetryRunnable != null) {
                handler.removeCallbacks(audioRetryRunnable);
            }
            final String expectedId = currentCallId;
            audioRetryRunnable = () -> {
                if (finishing || messageStarted || !callActive) {
                    return;
                }
                JSONObject active = controller.activeCall();
                if (active != null
                        && expectedId.equals(active.optString("id", ""))) {
                    call = active;
                    maybeStartMessage(active);
                } else {
                    messageStarted = true;
                    speakWithTts(text);
                }
            };
            handler.postDelayed(audioRetryRunnable, 500);
            return;
        }
        // Аудио-приветствие так и не появилось за ~20 c — не держим
        // пользователя в тишине, озвучиваем системным TTS.
        messageStarted = true;
        speakWithTts(text);
    }

    private void startAudioDownload(final String audioUrl, final String text) {
        final String callId = currentCallId;
        final File target = new File(
                getCacheDir(), "jarvis_call_" + callId + ".mp3");
        if (target.isFile() && target.length() > 0) {
            playAudioFile(target, text);
            return;
        }
        Thread thread = new Thread(() -> {
            final boolean ok = JarvisApi.downloadCallAudio(
                    getApplicationContext(), audioUrl, target);
            runOnUiThread(() -> {
                if (!isSessionActive()) {
                    return;
                }
                if (ok && target.isFile() && target.length() > 0) {
                    playAudioFile(target, text);
                } else {
                    speakWithTts(text);
                }
            });
        }, "JARVIS-CallAudioDownload");
        thread.setDaemon(true);
        thread.start();
    }

    private void playAudioFile(final File file, final String fallbackText) {
        if (!isSessionActive()) {
            return;
        }
        restoreRecognizerSounds();
        stopListening();
        stopMediaPlayer();
        final int seq = ++mediaSeq;
        startMediaFile(file, fallbackText, seq);
    }

    private void startMediaFile(
            final File file, final String fallbackText, final int seq) {
        try {
            mediaPlayer = new MediaPlayer();
            mediaPlayer.setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build());
            mediaPlayer.setDataSource(file.getAbsolutePath());
            mediaPlayer.setOnCompletionListener(mp -> {
                if (!isSessionActive() || seq != mediaSeq) {
                    return;
                }
                onAssistantSpeechFinished();
            });
            mediaPlayer.setOnErrorListener((mp, what, extra) -> {
                if (isSessionActive() && seq == mediaSeq) {
                    stopMediaPlayer();
                    speakWithTts(fallbackText);
                }
                return true;
            });
            mediaPlayer.prepare();
            mediaPlayer.start();
        } catch (Exception error) {
            stopMediaPlayer();
            if (isSessionActive()) {
                speakWithTts(fallbackText);
            }
        }
    }

    /**
     * Ответ в звонке: скачиваем mp3 Edge TTS целиком во временный файл и
     * играем локально. Раньше MediaPlayer читал chunked-поток напрямую и
     * периодически обрывался по таймауту, из-за чего реплика озвучивалась
     * системным TTS — голос менялся от реплики к реплике. Локальный файл
     * всегда звучит выбранным голосом персонажа; при сетевом сбое — повторы.
     */
    private void playStreamUrl(final String streamPath, final String fallbackText) {
        if (!isSessionActive()) {
            return;
        }
        restoreRecognizerSounds();
        stopListening();
        stopMediaPlayer();
        final int seq = ++mediaSeq;
        final String server = JarvisApi.base(getApplicationContext());
        final String auth = JarvisApi.token(getApplicationContext());
        if (server.isEmpty() || auth.isEmpty() || streamPath.isEmpty()) {
            speakWithTts(fallbackText);
            return;
        }
        final File target = new File(
                getCacheDir(),
                "jarvis_call_reply_" + currentCallId + "_"
                        + System.nanoTime() + ".mp3");
        Thread thread = new Thread(() -> {
            boolean ok = false;
            for (int attempt = 0; attempt < 3; attempt++) {
                if (!isSessionActive() || seq != mediaSeq) {
                    break;
                }
                ok = JarvisApi.downloadCallAudio(
                        getApplicationContext(), streamPath, target);
                if (ok && target.isFile() && target.length() > 0) {
                    break;
                }
                ok = false;
                try {
                    Thread.sleep(350L * (attempt + 1));
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
            final boolean ready = ok && target.isFile()
                    && target.length() > 0;
            runOnUiThread(() -> {
                if (!isSessionActive() || seq != mediaSeq) {
                    target.delete();
                    return;
                }
                if (ready) {
                    startMediaFile(target, fallbackText, seq);
                } else {
                    target.delete();
                    speakWithTts(fallbackText);
                }
            });
        }, "JARVIS-CallReplyAudio");
        thread.setDaemon(true);
        thread.start();
    }

    private void speakWithTts(final String text) {
        if (!isSessionActive()) {
            return;
        }
        restoreRecognizerSounds();
        stopListening();
        stopMediaPlayer();
        final int seq = ++ttsSeq;
        try {
            if (tts != null) {
                try {
                    tts.shutdown();
                } catch (Exception ignored) {
                }
                tts = null;
            }
            tts = new TextToSpeech(this, status -> {
                if (!isSessionActive() || seq != ttsSeq) {
                    return;
                }
                if (status != TextToSpeech.SUCCESS) {
                    handler.postDelayed(() -> {
                        if (isSessionActive() && seq == ttsSeq) {
                            onAssistantSpeechFinished();
                        }
                    }, 500);
                    return;
                }
                try {
                    int result = tts.setLanguage(new Locale("ru", "RU"));
                    if (result == TextToSpeech.LANG_MISSING_DATA
                            || result == TextToSpeech.LANG_NOT_SUPPORTED) {
                        onAssistantSpeechFinished();
                        return;
                    }
                    String cid = lastCharacterId;
                    float pitch = 0.88f;
                    float rate = 1.0f;
                    if ("sakura".equals(cid)) {
                        pitch = 1.22f;
                        rate = 1.05f;
                    } else if ("kira".equals(cid)) {
                        pitch = 1.08f;
                    }
                    tts.setPitch(pitch);
                    tts.setSpeechRate(rate);
                    tts.setOnUtteranceProgressListener(
                            new UtteranceProgressListener() {
                                @Override
                                public void onStart(String utteranceId) {
                                }

                                @Override
                                public void onDone(String utteranceId) {
                                    runOnUiThread(() -> {
                                        if (isSessionActive() && seq == ttsSeq) {
                                            onAssistantSpeechFinished();
                                        }
                                    });
                                }

                                @Override
                                public void onError(String utteranceId) {
                                    runOnUiThread(() -> {
                                        if (isSessionActive() && seq == ttsSeq) {
                                            onAssistantSpeechFinished();
                                        }
                                    });
                                }
                            });
                    tts.speak(
                            text,
                            TextToSpeech.QUEUE_FLUSH,
                            null,
                            "jarvis-call-" + currentCallId + "-" + seq);
                } catch (Exception error) {
                    handler.postDelayed(() -> {
                        if (isSessionActive() && seq == ttsSeq) {
                            onAssistantSpeechFinished();
                        }
                    }, 500);
                }
            });
        } catch (Exception error) {
            handler.postDelayed(() -> {
                if (isSessionActive() && seq == ttsSeq) {
                    onAssistantSpeechFinished();
                }
            }, 500);
        }
    }

    private void onAssistantSpeechFinished() {
        if (!isSessionActive()) {
            return;
        }
        Log.i("JarvisCall", "assistant speech finished, start listening");
        scheduleListening(350);
    }

    private void stopMediaPlayer() {
        mediaSeq++;
        if (mediaPlayer != null) {
            try {
                if (mediaPlayer.isPlaying()) {
                    mediaPlayer.stop();
                }
            } catch (Exception ignored) {
            }
            try {
                mediaPlayer.release();
            } catch (Exception ignored) {
            }
            mediaPlayer = null;
        }
    }

    private void cleanupReplyAudioFiles() {
        File cache = getCacheDir();
        File[] files = cache == null ? null : cache.listFiles();
        if (files == null) {
            return;
        }
        for (File item : files) {
            String name = item.getName();
            if (name.startsWith("jarvis_call_reply_")
                    && name.endsWith(".mp3")) {
                try {
                    item.delete();
                } catch (Exception ignored) {
                }
            }
        }
    }

    private void stopAudio() {
        if (audioRetryRunnable != null) {
            handler.removeCallbacks(audioRetryRunnable);
            audioRetryRunnable = null;
        }
        restoreRecognizerSounds();
        stopMediaPlayer();
        cleanupReplyAudioFiles();
        if (tts != null) {
            try {
                tts.stop();
            } catch (Exception ignored) {
            }
            try {
                tts.shutdown();
            } catch (Exception ignored) {
            }
            tts = null;
        }
    }

    // ------------------------------------------------------------------
    // Живой разговор: прослушивание, VAD, отправка реплик
    // ------------------------------------------------------------------

    private boolean isSessionActive() {
        return callActive && !finishing && sessionStarted;
    }

    private boolean isLiveActive(int gen) {
        return callActive && !finishing && sessionStarted && gen == liveGeneration;
    }

    private void scheduleListening(long delayMs) {
        if (!isSessionActive()) {
            return;
        }
        if (nextListenRunnable != null) {
            handler.removeCallbacks(nextListenRunnable);
        }
        nextListenRunnable = () -> {
            nextListenRunnable = null;
            if (!isSessionActive()) {
                return;
            }
            statusText.setText("Слушаю…");
            beginListening();
        };
        handler.postDelayed(nextListenRunnable, Math.max(0L, delayMs));
    }

    private void beginListening() {
        if (!isSessionActive()) {
            return;
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            statusText.setText("Нужен доступ к микрофону");
            if (!audioPermissionRequested) {
                audioPermissionRequested = true;
                requestPermissions(new String[]{
                        Manifest.permission.RECORD_AUDIO}, REQ_AUDIO);
            }
            return;
        }
        stopListening();
        final int gen = liveGeneration;
        statusText.setText("Слушаю…");
        if (SpeechRecognizer.isRecognitionAvailable(this)
                && recognizerFailures < 3) {
            startSpeechRecognition(gen);
        } else {
            startAudioCapture(gen);
        }
    }

    private void startAudioCapture(final int gen) {
        Log.i("JarvisCall", "begin listening gen=" + gen);
        Thread thread = new Thread(
                () -> captureUtterance(gen), "JARVIS-CallListen");
        recordThread = thread;
        thread.setDaemon(true);
        thread.start();
    }

    private void cleanupRecognizer(SpeechRecognizer recognizer) {
        if (recognizer == null) {
            return;
        }
        boolean current = speechRecognizer == recognizer;
        if (current) {
            speechRecognizer = null;
            recognizerListening = false;
        }
        try {
            recognizer.destroy();
        } catch (Exception ignored) {
        } finally {
            if (current) {
                // Возвращаем громкость системных потоков сразу после
                // окончания распознавания (в т.ч. при ошибке), иначе
                // они остаются приглушёнными до TTS или guard-таймаута.
                restoreRecognizerSounds();
            }
        }
    }

    private static boolean isServiceRecognizerError(int error) {
        return error == SpeechRecognizer.ERROR_NETWORK_TIMEOUT
                || error == SpeechRecognizer.ERROR_NETWORK
                || error == SpeechRecognizer.ERROR_SERVER
                || error == SpeechRecognizer.ERROR_CLIENT
                || error == SpeechRecognizer.ERROR_RECOGNIZER_BUSY
                || error == SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS
                || error == SpeechRecognizer.ERROR_SERVER_DISCONNECTED
                || error == SpeechRecognizer.ERROR_TOO_MANY_REQUESTS
                || error == 12
                || error == 13;
    }

    private void startSpeechRecognition(final int gen) {
        if (!isLiveActive(gen)) {
            return;
        }
        try {
            final SpeechRecognizer recognizer =
                    SpeechRecognizer.createSpeechRecognizer(this);
            speechRecognizer = recognizer;
            recognizer.setRecognitionListener(new RecognitionListener() {
                @Override
                public void onReadyForSpeech(Bundle params) {
                    if (isLiveActive(gen)) {
                        statusText.setText("Говорите…");
                    }
                }

                @Override
                public void onBeginningOfSpeech() {
                    if (isLiveActive(gen)) {
                        statusText.setText("Говорите…");
                    }
                }

                @Override
                public void onRmsChanged(float rmsdB) {
                }

                @Override
                public void onBufferReceived(byte[] buffer) {
                }

                @Override
                public void onEndOfSpeech() {
                    if (isLiveActive(gen)) {
                        statusText.setText("Обрабатываю…");
                    }
                }

                @Override
                public void onError(int error) {
                    Log.i("JarvisCall", "recognizer error=" + error);
                    cleanupRecognizer(recognizer);
                    if (!isLiveActive(gen)) {
                        return;
                    }
                    if (isServiceRecognizerError(error)) {
                        recognizerFailures++;
                        if (recognizerFailures >= 3) {
                            Log.i("JarvisCall",
                                    "switching to audio capture fallback");
                        }
                    }
                    scheduleListening(
                            recognizerFailures >= 3 ? 250 : 350);
                }

                @Override
                public void onResults(Bundle results) {
                    cleanupRecognizer(recognizer);
                    if (!isLiveActive(gen)) {
                        return;
                    }
                    ArrayList<String> matches = results == null ? null
                            : results.getStringArrayList(
                                    SpeechRecognizer.RESULTS_RECOGNITION);
                    String text = matches != null && !matches.isEmpty()
                            ? matches.get(0) : "";
                    text = text == null ? "" : text.trim();
                    Log.i("JarvisCall",
                            "recognizer result chars=" + text.length());
                    if (text.isEmpty()) {
                        scheduleListening(200);
                        return;
                    }
                    submitRecognizedText(text, gen);
                }

                @Override
                public void onPartialResults(Bundle partialResults) {
                    if (!isLiveActive(gen) || partialResults == null) {
                        return;
                    }
                    ArrayList<String> partial = partialResults
                            .getStringArrayList(
                                    SpeechRecognizer.RESULTS_RECOGNITION);
                    if (partial == null || partial.isEmpty()) {
                        return;
                    }
                    String text = partial.get(0);
                    if (text != null && !text.trim().isEmpty()) {
                        heardText.setText("Вы: " + text.trim());
                        heardText.setVisibility(View.VISIBLE);
                    }
                }

                @Override
                public void onEvent(int eventType, Bundle params) {
                }
            });
            Intent intent = new Intent(
                    RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
            intent.putExtra(
                    RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                    RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
            intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ru-RU");
            intent.putExtra(
                    RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "ru-RU");
            intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
            intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
            intent.putExtra(
                    RecognizerIntent.EXTRA_CALLING_PACKAGE, getPackageName());
            muteRecognizerSounds();
            recognizerListening = true;
            recognizer.startListening(intent);
            Log.i("JarvisCall", "speech recognizer start gen=" + gen);
        } catch (Exception error) {
            Log.w("JarvisCall", "recognizer start failed: " + error);
            restoreRecognizerSounds();
            cleanupRecognizer(speechRecognizer);
            recognizerFailures++;
            scheduleListening(300);
        }
    }

    private void stopListening() {
        liveGeneration++;
        restoreRecognizerSounds();
        SpeechRecognizer recognizer = speechRecognizer;
        speechRecognizer = null;
        recognizerListening = false;
        if (recognizer != null) {
            try {
                recognizer.cancel();
            } catch (Exception ignored) {
            }
            try {
                recognizer.destroy();
            } catch (Exception ignored) {
            }
        }
        AudioRecord rec;
        synchronized (audioLock) {
            rec = audioRecord;
            audioRecord = null;
        }
        if (rec != null) {
            // Только останавливаем запись, чтобы разбудить read() в потоке
            // захвата; release() делает сам поток в finally.
            try {
                if (rec.getRecordingState()
                        == AudioRecord.RECORDSTATE_RECORDING) {
                    rec.stop();
                }
            } catch (Exception ignored) {
            }
        }
        Thread thread = recordThread;
        recordThread = null;
        if (thread != null && thread != Thread.currentThread()) {
            try {
                thread.interrupt();
            } catch (Exception ignored) {
            }
        }
    }

    private void releaseRecord(AudioRecord record) {
        if (record == null) {
            return;
        }
        try {
            if (record.getRecordingState()
                    == AudioRecord.RECORDSTATE_RECORDING) {
                record.stop();
            }
        } catch (Exception ignored) {
        }
        try {
            record.release();
        } catch (Exception ignored) {
        }
    }

    private AudioRecord createAudioRecord(int bufferSize) {
        int[] sources = new int[]{
                MediaRecorder.AudioSource.MIC,
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                MediaRecorder.AudioSource.VOICE_COMMUNICATION,
        };
        for (int source : sources) {
            try {
                AudioRecord rec = new AudioRecord(
                        source,
                        SAMPLE_RATE,
                        AudioFormat.CHANNEL_IN_MONO,
                        AudioFormat.ENCODING_PCM_16BIT,
                        bufferSize);
                if (rec.getState() == AudioRecord.STATE_INITIALIZED) {
                    Log.i("JarvisCall", "audio source=" + source);
                    return rec;
                }
                try {
                    rec.release();
                } catch (Exception ignored) {
                }
            } catch (Exception ignored) {
            }
        }
        return null;
    }

    private void postListenError(final int gen, final String message) {
        Log.w("JarvisCall", "listen error: " + message);
        handler.post(() -> {
            if (!isLiveActive(gen)) {
                return;
            }
            statusText.setText(message);
            scheduleListening(1500);
        });
    }

    private void captureUtterance(final int gen) {
        AudioRecord record = null;
        boolean ownsRecord = false;
        try {
            int minBuffer = AudioRecord.getMinBufferSize(
                    SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT);
            if (minBuffer <= 0) {
                minBuffer = SAMPLE_RATE * 2 / 5;
            }
            int bufferSize = Math.max(minBuffer * 2, FRAME_SAMPLES * 2 * 8);
            record = createAudioRecord(bufferSize);
            if (record == null) {
                postListenError(gen, "Микрофон недоступен");
                return;
            }
            synchronized (audioLock) {
                if (gen != liveGeneration || !isSessionActive()) {
                    return;
                }
                audioRecord = record;
                ownsRecord = true;
            }
            record.startRecording();
            if (record.getRecordingState()
                    != AudioRecord.RECORDSTATE_RECORDING) {
                postListenError(gen, "Микрофон занят");
                return;
            }
            Log.i("JarvisCall", "audio record started gen=" + gen);
            short[] frame = new short[FRAME_SAMPLES];
            final int preLen = 10;
            short[][] preRoll = new short[preLen][];
            int preCount = 0;
            int preIndex = 0;
            double noiseFloor = 0.006;
            double peakRms = 0.0;
            long peakAt = SystemClock.elapsedRealtime();
            int loudStreak = 0;
            boolean speechStarted = false;
            ByteArrayOutputStream speech = new ByteArrayOutputStream(16000);
            int totalSamples = 0;
            int silenceFrames = 0;
            int voicedFrames = 0;
            final int maxSamples = SAMPLE_RATE * 16;
            while (isLiveActive(gen)
                    && !Thread.currentThread().isInterrupted()) {
                int read = record.read(frame, 0, frame.length);
                if (read < 0) {
                    break;
                }
                if (read == 0) {
                    continue;
                }
                short[] copy = Arrays.copyOf(frame, read);
                double sum = 0.0;
                for (int i = 0; i < read; i++) {
                    double value = copy[i] / 32768.0;
                    sum += value * value;
                }
                double rms = Math.sqrt(sum / read);
                if (rms > peakRms) {
                    peakRms = rms;
                }
                long nowMs = SystemClock.elapsedRealtime();
                if (nowMs - peakAt >= 3000 && !speechStarted) {
                    Log.i("JarvisCall", "mic rms peak="
                            + String.format(Locale.US, "%.4f", peakRms)
                            + " noise="
                            + String.format(Locale.US, "%.4f", noiseFloor)
                            + " gen=" + gen);
                    peakRms = 0.0;
                    peakAt = nowMs;
                }
                preRoll[preIndex] = copy;
                preIndex = (preIndex + 1) % preLen;
                if (preCount < preLen) {
                    preCount++;
                }
                if (!speechStarted) {
                    if (rms < noiseFloor * 1.8 + 0.002) {
                        noiseFloor = noiseFloor * 0.97 + rms * 0.03;
                    }
                    if (noiseFloor < 0.002) {
                        noiseFloor = 0.002;
                    } else if (noiseFloor > 0.04) {
                        noiseFloor = 0.04;
                    }
                    double threshold = Math.max(
                            0.010, noiseFloor * 2.2 + 0.002);
                    if (rms > threshold) {
                        loudStreak++;
                        if (loudStreak >= 3) {
                            speechStarted = true;
                            Log.i("JarvisCall", "speech detected rms="
                                    + String.format(Locale.US, "%.4f", rms));
                            speech.reset();
                            totalSamples = 0;
                            silenceFrames = 0;
                            voicedFrames = 0;
                            for (int i = 0; i < preCount; i++) {
                                short[] part = preRoll[
                                        (preIndex - preCount + i
                                                + preLen * 2) % preLen];
                                if (part == null) {
                                    continue;
                                }
                                writeShorts(speech, part, part.length);
                                totalSamples += part.length;
                            }
                            handler.post(() -> {
                                if (isLiveActive(gen)) {
                                    statusText.setText("Говорите…");
                                }
                            });
                        }
                    } else {
                        loudStreak = 0;
                    }
                } else {
                    writeShorts(speech, copy, copy.length);
                    totalSamples += copy.length;
                    double silenceThreshold = Math.max(0.010, noiseFloor * 2.2);
                    if (rms >= Math.max(0.008, noiseFloor * 1.8)) {
                        voicedFrames++;
                    }
                    if (rms < silenceThreshold) {
                        silenceFrames++;
                    } else {
                        silenceFrames = 0;
                    }
                    if (silenceFrames >= 45) { // ~900 мс тишины
                        if (totalSamples >= SAMPLE_RATE * 3 / 10
                                && voicedFrames >= 8) {
                            break;
                        }
                        speechStarted = false;
                        speech.reset();
                        totalSamples = 0;
                        silenceFrames = 0;
                        voicedFrames = 0;
                        loudStreak = 0;
                    }
                    if (totalSamples >= maxSamples) {
                        break;
                    }
                }
            }
            if (!isLiveActive(gen)) {
                return;
            }
            if (!speechStarted || totalSamples < SAMPLE_RATE * 2 / 10
                    || voicedFrames < 8) {
                handler.post(() -> {
                    if (isLiveActive(gen)) {
                        scheduleListening(120);
                    }
                });
                return;
            }
            final byte[] wav = pcmToWav(speech.toByteArray());
            handler.post(() -> {
                if (isLiveActive(gen)) {
                    submitUtterance(wav, gen);
                }
            });
        } catch (SecurityException error) {
            postListenError(gen, "Нет разрешения на микрофон");
        } catch (Exception error) {
            postListenError(gen, "Ошибка микрофона");
        } finally {
            if (ownsRecord) {
                synchronized (audioLock) {
                    if (audioRecord == record) {
                        audioRecord = null;
                    }
                }
            }
            releaseRecord(record);
        }
    }

    private void submitUtterance(final byte[] wav, int gen) {
        if (!isLiveActive(gen)) {
            return;
        }
        stopListening();
        final int turnGen = liveGeneration;
        final String callId = currentCallId;
        if (callId.isEmpty() || wav == null || wav.length <= 44) {
            scheduleListening(120);
            return;
        }
        statusText.setText("Обрабатываю…");
        Log.i("JarvisCall", "sending utterance bytes=" + wav.length
                + " call=" + callId);
        Thread thread = new Thread(
                () -> runTurnRequest(callId, turnGen, wav, null),
                "JARVIS-CallTurn");
        thread.setDaemon(true);
        thread.start();
    }

    private void submitRecognizedText(final String text, int gen) {
        if (!isLiveActive(gen)) {
            return;
        }
        stopListening();
        final int turnGen = liveGeneration;
        final String callId = currentCallId;
        if (callId.isEmpty() || text == null || text.trim().isEmpty()) {
            scheduleListening(120);
            return;
        }
        statusText.setText("Обрабатываю…");
        Log.i("JarvisCall", "sending recognized text chars="
                + text.trim().length() + " call=" + callId);
        Thread thread = new Thread(
                () -> runTurnRequest(callId, turnGen, null, text.trim()),
                "JARVIS-CallTurnText");
        thread.setDaemon(true);
        thread.start();
    }

    private void runTurnRequest(
            final String callId,
            final int turnGen,
            final byte[] wav,
            final String recognizedText) {
        try {
            JSONObject result = recognizedText != null
                    ? JarvisApi.callTurnText(
                            getApplicationContext(), callId, recognizedText)
                    : JarvisApi.callTurn(
                            getApplicationContext(), callId, wav);
            if (!isLiveActive(turnGen)) {
                return;
            }
            final String transcript = result.optString("transcript", "").trim();
            final String reply = result.optString("reply", "").trim();
            Log.i("JarvisCall", "turn result transcript=" + transcript.length()
                    + " reply=" + reply.length()
                    + " stream=" + !result.optString("stream_url", "").isEmpty());
            boolean empty = result.optBoolean("empty", false)
                    || (transcript.isEmpty() && reply.isEmpty());
            if (empty) {
                handler.post(() -> {
                    if (!isLiveActive(turnGen)) {
                        return;
                    }
                    statusText.setText("Слушаю…");
                    scheduleListening(150);
                });
                return;
            }
            boolean audioReady = result.optBoolean("audio_ready", false);
            String audioUrl = result.optString("audio_url", "").trim();
            String streamUrl = result.optString("stream_url", "").trim();
            File audioFile = null;
            if (streamUrl.isEmpty() && audioReady
                    && !audioUrl.isEmpty() && !reply.isEmpty()) {
                File candidate = new File(
                        getCacheDir(),
                        "jarvis_call_reply_" + callId + "_"
                                + System.nanoTime() + ".mp3");
                if (JarvisApi.downloadCallAudio(
                        getApplicationContext(), audioUrl, candidate)
                        && candidate.isFile()
                        && candidate.length() > 0) {
                    audioFile = candidate;
                }
            }
            final File finalAudio = audioFile;
            final String finalStream = streamUrl;
            handler.post(() -> {
                if (!isLiveActive(turnGen)) {
                    return;
                }
                if (!transcript.isEmpty()) {
                    heardText.setText("Вы: " + transcript);
                    heardText.setVisibility(View.VISIBLE);
                }
                if (reply.isEmpty()) {
                    statusText.setText("Слушаю…");
                    scheduleListening(150);
                    return;
                }
                messageText.setText(reply);
                messageText.setVisibility(View.VISIBLE);
                statusText.setText("Говорю…");
                if (finalAudio != null) {
                    playAudioFile(finalAudio, reply);
                } else if (!finalStream.isEmpty()) {
                    playStreamUrl(finalStream, reply);
                } else {
                    speakWithTts(reply);
                }
            });
        } catch (JarvisApi.CallEndedException ended) {
            handler.post(() -> {
                if (callActive && !finishing) {
                    finishWithMessage("Звонок завершён", 800);
                }
            });
        } catch (Exception error) {
            final String detail = error.getMessage() != null
                    ? error.getMessage() : error.getClass().getSimpleName();
            Log.w("JarvisCall", "turn error: " + detail);
            handler.post(() -> {
                if (!isLiveActive(turnGen)) {
                    return;
                }
                statusText.setText("Нет связи — попробую снова");
                messageText.setText(
                        "Не удалось получить ответ: " + detail);
                messageText.setVisibility(View.VISIBLE);
                scheduleListening(1800);
            });
        }
    }

    private static void writeShorts(
            ByteArrayOutputStream out, short[] data, int length) {
        for (int i = 0; i < length; i++) {
            int value = data[i];
            out.write(value & 0xFF);
            out.write((value >> 8) & 0xFF);
        }
    }

    private static byte[] pcmToWav(byte[] pcm) {
        int dataLen = pcm.length;
        int channels = 1;
        int bits = 16;
        int byteRate = SAMPLE_RATE * channels * bits / 8;
        int blockAlign = channels * bits / 8;
        ByteArrayOutputStream out = new ByteArrayOutputStream(44 + dataLen);
        writeAscii(out, "RIFF");
        writeIntLE(out, 36 + dataLen);
        writeAscii(out, "WAVE");
        writeAscii(out, "fmt ");
        writeIntLE(out, 16);
        writeShortLE(out, 1);
        writeShortLE(out, channels);
        writeIntLE(out, SAMPLE_RATE);
        writeIntLE(out, byteRate);
        writeShortLE(out, blockAlign);
        writeShortLE(out, bits);
        writeAscii(out, "data");
        writeIntLE(out, dataLen);
        out.write(pcm, 0, pcm.length);
        return out.toByteArray();
    }

    private static void writeAscii(ByteArrayOutputStream out, String text) {
        for (int i = 0; i < text.length(); i++) {
            out.write(text.charAt(i) & 0xFF);
        }
    }

    private static void writeIntLE(ByteArrayOutputStream out, int value) {
        out.write(value & 0xFF);
        out.write((value >> 8) & 0xFF);
        out.write((value >> 16) & 0xFF);
        out.write((value >> 24) & 0xFF);
    }

    private static void writeShortLE(ByteArrayOutputStream out, int value) {
        out.write(value & 0xFF);
        out.write((value >> 8) & 0xFF);
    }

    // ------------------------------------------------------------------
    // Жизненный цикл и разрешения
    // ------------------------------------------------------------------

    @Override
    public void onRequestPermissionsResult(
            int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_AUDIO) {
            return;
        }
        boolean granted = grantResults.length > 0
                && grantResults[0] == PackageManager.PERMISSION_GRANTED;
        if (granted) {
            if (isSessionActive()) {
                scheduleListening(200);
            }
        } else {
            statusText.setText("Без микрофона я вас не услышу");
        }
    }

    @Override
    public void onBackPressed() {
        if (finishing) {
            return;
        }
        if (sessionStarted) {
            controller.end();
        } else {
            localDeclined = true;
            controller.decline();
        }
    }

    @Override
    protected void onDestroy() {
        try {
            callActive = false;
            if (controller != null) {
                controller.clearListener(this);
            }
            stopListening();
            handler.removeCallbacksAndMessages(null);
            stopAudio();
            stopPulse();
        } finally {
            // Всегда возвращаем аудиомаршрут и освобождаем MediaPlayer,
            // даже если cleanup бросил исключение.
            resetCallAudioRoute();
            super.onDestroy();
        }
    }
}
