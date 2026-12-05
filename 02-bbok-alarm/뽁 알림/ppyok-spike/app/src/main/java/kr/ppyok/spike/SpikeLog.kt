package kr.ppyok.spike

import android.content.Context
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** 판정용 로그. 알림 본문·제목은 절대 기록하지 않는다 (설계서 8.3, P1). */
object SpikeLog {
    private lateinit var file: File

    fun init(c: Context) {
        if (!::file.isInitialized) file = File(c.applicationContext.filesDir, "spike_log.txt")
    }

    @Synchronized
    fun e(event: String, vararg kv: Pair<String, Any?>) {
        val t = System.currentTimeMillis()
        val s = SimpleDateFormat("MM-dd HH:mm:ss", Locale.KOREA).format(Date(t))
        val body = kv.joinToString(" ") { "${it.first}=${it.second}" }
        file.appendText("$t|$s|$event|$body\n")
    }

    @Synchronized
    fun all(): String = if (file.exists()) file.readText() else ""

    fun tail(n: Int): String = all().lines().filter { it.isNotBlank() }.takeLast(n).joinToString("\n")

    @Synchronized
    fun clear() { file.writeText("") }
}
