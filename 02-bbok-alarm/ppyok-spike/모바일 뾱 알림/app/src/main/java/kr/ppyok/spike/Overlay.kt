package kr.ppyok.spike

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.ComponentCallbacks
import android.content.Context
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

/**
 * S4/S5용 오버레이. 캐릭터 창과 알림창은 별도 윈도우다 (설계서 2.3).
 * 각 윈도우는 자기 영역만 차지하므로 바깥 터치는 아래 앱으로 전달되어야 한다 (직접 눈으로 확인).
 */
object Overlay {
    @Volatile var panelOpen = false
    private var charView: View? = null
    private var panelView: View? = null
    private var cbRegistered = false

    private fun dp(c: Context, v: Int) = (v * c.resources.displayMetrics.density).toInt()
    private fun wm(c: Context) = c.applicationContext.getSystemService(Context.WINDOW_SERVICE) as WindowManager

    fun canDraw(c: Context) = Settings.canDrawOverlays(c)

    @Suppress("DEPRECATION")
    fun usageAllowed(c: Context): Boolean {
        val ops = c.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        return ops.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, android.os.Process.myUid(), c.packageName) ==
            AppOpsManager.MODE_ALLOWED
    }

    /** 최근 30초 내 마지막 포그라운드 패키지. 권한 없으면 null. */
    @Suppress("DEPRECATION")
    fun foregroundPkg(c: Context): String? {
        if (!usageAllowed(c)) return null
        val usm = c.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val now = System.currentTimeMillis()
        val ev = usm.queryEvents(now - 30_000, now)
        val e = UsageEvents.Event()
        var last: String? = null
        while (ev.hasNextEvent()) {
            ev.getNextEvent(e)
            if (e.eventType == UsageEvents.Event.MOVE_TO_FOREGROUND) last = e.packageName
        }
        return last
    }

    private fun overlayParams(c: Context, w: Int, flags: Int, gravity: Int) =
        WindowManager.LayoutParams(
            w, WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            flags, PixelFormat.TRANSLUCENT
        ).also { it.gravity = gravity }

    fun showCharacter(c0: Context, reason: String = "manual") {
        val c = c0.applicationContext
        val fg = foregroundPkg(c)
        if (!canDraw(c)) { SpikeLog.e("OVERLAY_DENIED", "reason" to reason, "fg" to fg); return }
        if (charView != null) return
        try {
            val tv = TextView(c).apply {
                text = "뾱"; textSize = 18f; setTextColor(Color.WHITE); gravity = Gravity.CENTER
                background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(Color.parseColor("#E8590C")) }
                contentDescription = "뾱알림 캐릭터"
                setOnClickListener { SpikeLog.e("CHAR_TAP"); togglePanel(c) }
            }
            val size = dp(c, 56)
            val p = overlayParams(c, size,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL,
                Gravity.END or Gravity.CENTER_VERTICAL)
            p.height = size
            wm(c).addView(tv, p)
            charView = tv
            SpikeLog.e("OVERLAY_SHOWN", "reason" to reason, "fg" to fg)
            registerRotation(c)
        } catch (e: Exception) {
            SpikeLog.e("OVERLAY_FAIL", "err" to e.javaClass.simpleName, "fg" to fg)
        }
    }

    fun hideAll(c0: Context) {
        val c = c0.applicationContext
        closePanel(c)
        charView?.let { try { wm(c).removeView(it) } catch (_: Exception) {} }
        charView = null
        SpikeLog.e("OVERLAY_HIDDEN")
    }

    private fun togglePanel(c: Context) = if (panelView == null) openPanel(c) else closePanel(c)

    private fun openPanel(c: Context) {
        try {
            val root = LinearLayout(c).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(c, 16), dp(c, 16), dp(c, 16), dp(c, 16))
                background = GradientDrawable().apply { setColor(Color.WHITE); cornerRadius = dp(c, 16).toFloat(); setStroke(dp(c, 2), Color.DKGRAY) }
                setOnTouchListener { _, ev ->
                    if (ev.action == MotionEvent.ACTION_OUTSIDE) { SpikeLog.e("OUTSIDE_TOUCH"); closePanel(c) }
                    false
                }
            }
            root.addView(TextView(c).apply { text = "테스트 알림창"; textSize = 16f; setTextColor(Color.BLACK) })
            for (i in 1..2) root.addView(Button(c).apply {
                text = "알림 항목 $i"
                setOnClickListener { SpikeLog.e("PANEL_ITEM_TAP", "item" to i) }
            })
            root.addView(Button(c).apply {
                text = "닫기"
                setOnClickListener { SpikeLog.e("PANEL_CLOSE_BTN"); closePanel(c) }
            })
            val p = overlayParams(c, dp(c, 280),
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                    WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH,
                Gravity.CENTER)
            wm(c).addView(root, p)
            panelView = root
            panelOpen = true
            SpikeLog.e("PANEL_OPEN")
        } catch (e: Exception) {
            SpikeLog.e("PANEL_FAIL", "err" to e.javaClass.simpleName)
        }
    }

    private fun closePanel(c: Context) {
        panelView?.let { try { wm(c).removeView(it) } catch (_: Exception) {} }
        if (panelView != null) SpikeLog.e("PANEL_CLOSED")
        panelView = null
        panelOpen = false
    }

    private fun registerRotation(c: Context) {
        if (cbRegistered) return
        cbRegistered = true
        c.registerComponentCallbacks(object : ComponentCallbacks {
            override fun onConfigurationChanged(n: Configuration) {
                SpikeLog.e("ROTATE", "orientation" to n.orientation,
                    "charAlive" to (charView?.isAttachedToWindow == true),
                    "panelAlive" to (panelView?.isAttachedToWindow == true))
            }
            override fun onLowMemory() {}
        })
    }

    /** S5: N초 뒤 캐릭터 표시. 그 사이 금융·보안 앱으로 이동해 시험한다. */
    fun showAfterDelay(c: Context, sec: Int) {
        SpikeLog.e("S5_TIMER_START", "sec" to sec)
        Handler(Looper.getMainLooper()).postDelayed({ showCharacter(c, "s5_timer") }, sec * 1000L)
    }
}
