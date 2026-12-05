package kr.ppyok.spike

import android.content.ComponentName
import android.os.Build
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification

class SpikeListener : NotificationListenerService() {
    companion object {
        @Volatile var connected = false

        fun reasonName(r: Int) = when (r) {
            1 -> "CLICK"; 2 -> "CANCEL(사용자 밀기)"; 3 -> "CANCEL_ALL(전체 지우기)"
            4 -> "ERROR"; 5 -> "PACKAGE_CHANGED"; 6 -> "USER_STOPPED"; 7 -> "PACKAGE_BANNED"
            8 -> "APP_CANCEL"; 9 -> "APP_CANCEL_ALL"; 10 -> "LISTENER_CANCEL"
            11 -> "LISTENER_CANCEL_ALL"; 12 -> "GROUP_SUMMARY_CANCELED"; 13 -> "GROUP_OPTIMIZATION"
            14 -> "PACKAGE_SUSPENDED"; 15 -> "PROFILE_TURNED_OFF"; 16 -> "UNAUTOBUNDLED"
            17 -> "CHANNEL_BANNED"; 18 -> "SNOOZED"; 19 -> "TIMEOUT"; 20 -> "CHANNEL_REMOVED"
            21 -> "CLEAR_DATA"; 22 -> "ASSISTANT_CANCEL"
            else -> "UNKNOWN"
        }
    }

    override fun onCreate() {
        super.onCreate()
        SpikeLog.init(this)
        SpikeLog.e("LISTENER_SERVICE_CREATE", "pid" to android.os.Process.myPid())
    }

    override fun onListenerConnected() {
        connected = true
        val n = try { activeNotifications.size } catch (e: Exception) { -1 }
        SpikeLog.e("LISTENER_CONNECTED", "active" to n)
    }

    override fun onListenerDisconnected() {
        connected = false
        SpikeLog.e("LISTENER_DISCONNECTED")
        if (Build.VERSION.SDK_INT >= 24) {
            requestRebind(ComponentName(this, SpikeListener::class.java))
            SpikeLog.e("REBIND_REQUESTED")
        }
    }

    override fun onDestroy() {
        connected = false
        SpikeLog.e("LISTENER_SERVICE_DESTROY")
        super.onDestroy()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val n = sbn.notification
        SpikeLog.e(
            "NOTI_POSTED",
            "pkg" to sbn.packageName,
            "id" to sbn.id,
            "key" to Integer.toHexString(sbn.key.hashCode()),
            "self" to (sbn.packageName == packageName),
            "ongoing" to sbn.isOngoing,
            "groupSummary" to ((n.flags and android.app.Notification.FLAG_GROUP_SUMMARY) != 0),
            "hasGroup" to (n.group != null),
            "category" to n.category
        )
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification, rm: RankingMap, reason: Int) {
        val n = sbn.notification
        SpikeLog.e(
            "NOTI_REMOVED",
            "pkg" to sbn.packageName,
            "id" to sbn.id,
            "key" to Integer.toHexString(sbn.key.hashCode()),
            "reason" to reason,
            "reasonName" to reasonName(reason),
            "groupSummary" to ((n.flags and android.app.Notification.FLAG_GROUP_SUMMARY) != 0),
            "hasGroup" to (n.group != null),
            "panelOpen" to Overlay.panelOpen
        )
    }
}
