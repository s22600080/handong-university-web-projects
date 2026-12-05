package kr.ppyok.spike

import android.Manifest
import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast

class MainActivity : Activity() {
    private lateinit var status: TextView
    private lateinit var logView: TextView
    private var nid = 1000

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        val col = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(12), dp(12), dp(12), dp(12)) }
        status = TextView(this); col.addView(status)
        fun btn(t: String, a: () -> Unit) = col.addView(Button(this).apply { text = t; setOnClickListener { a(); refresh() } })

        btn("1. 알림 접근 설정 열기") { startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) }
        btn("2. 다른 앱 위에 표시 설정 열기") {
            startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
        }
        btn("3. 사용 기록 접근 설정 열기 (S5 포그라운드 기록용)") { startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS)) }
        btn("4. 알림 권한 요청 (Android 13+)") {
            if (Build.VERSION.SDK_INT >= 33) requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        btn("S1/S2: 테스트 알림 1개 보내기") { sendTest(1) }
        btn("S2-6: 그룹 알림 3개 + 요약 보내기") { sendTest(3) }
        btn("S4: 캐릭터 표시") { Overlay.showCharacter(this, "manual") }
        btn("S4: 캐릭터 숨기기") { Overlay.hideAll(this) }
        btn("S5: 10초 뒤 캐릭터 표시 (그 사이 금융앱으로 이동)") { Overlay.showAfterDelay(this, 10) }
        for (m in listOf("경고없음", "경고있음", "차단·기능제한")) {
            btn("S5 메모: $m") { SpikeLog.e("S5_NOTE", "result" to m, "fg" to Overlay.foregroundPkg(this)) }
        }
        btn("로그 새로고침") {}
        btn("로그 전체 복사") {
            (getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager)
                .setPrimaryClip(ClipData.newPlainText("spike_log", SpikeLog.all()))
            Toast.makeText(this, "복사됨", Toast.LENGTH_SHORT).show()
        }
        btn("로그 지우기") { SpikeLog.clear() }
        logView = TextView(this).apply { textSize = 10f; typeface = android.graphics.Typeface.MONOSPACE; setTextIsSelectable(true) }
        col.addView(logView)
        setContentView(ScrollView(this).apply { addView(col) })
    }

    override fun onResume() {
        super.onResume()
        SpikeLog.e("PERM_STATE", "listenerEnabled" to listenerEnabled(), "connected" to SpikeListener.connected,
            "overlay" to Overlay.canDraw(this), "usage" to Overlay.usageAllowed(this))
        refresh()
    }

    private fun listenerEnabled(): Boolean {
        val s = Settings.Secure.getString(contentResolver, "enabled_notification_listeners") ?: return false
        return s.contains(packageName)
    }

    private fun refresh() {
        status.text = "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}) ${Build.MANUFACTURER} ${Build.MODEL}\n" +
            "알림 접근: ${listenerEnabled()} / 리스너 연결: ${SpikeListener.connected}\n" +
            "오버레이: ${Overlay.canDraw(this)} / 사용기록: ${Overlay.usageAllowed(this)}"
        logView.text = SpikeLog.tail(80)
    }

    private fun sendTest(count: Int) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("spike", "Spike 테스트", NotificationManager.IMPORTANCE_DEFAULT))
        val pi = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        fun build(title: String, group: Boolean, summary: Boolean = false) =
            Notification.Builder(this, "spike")
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle(title).setContentText("spike test")
                .setContentIntent(pi).setAutoCancel(true)
                .apply { if (group) setGroup("spike_g"); if (summary) setGroupSummary(true) }
                .build()
        for (i in 1..count) {
            nm.notify(++nid, build("테스트 $nid", count > 1))
            SpikeLog.e("SENT", "id" to nid, "grouped" to (count > 1))
        }
        if (count > 1) { nm.notify(++nid, build("그룹 요약", true, true)); SpikeLog.e("SENT", "id" to nid, "summary" to true) }
    }
}
