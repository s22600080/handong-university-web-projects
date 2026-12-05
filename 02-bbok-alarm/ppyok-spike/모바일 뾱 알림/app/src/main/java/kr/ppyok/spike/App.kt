package kr.ppyok.spike

import android.app.Application

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        SpikeLog.init(this)
        SpikeLog.e("APP_START", "pid" to android.os.Process.myPid())
    }
}
