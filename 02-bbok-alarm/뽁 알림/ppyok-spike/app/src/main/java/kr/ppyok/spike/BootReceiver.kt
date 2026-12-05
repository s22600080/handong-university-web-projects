package kr.ppyok.spike

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** S1-5: 재부팅 시각 기록. 이후 LISTENER_CONNECTED까지의 시간이 복구 시간. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        SpikeLog.init(context)
        SpikeLog.e("BOOT_COMPLETED")
    }
}
