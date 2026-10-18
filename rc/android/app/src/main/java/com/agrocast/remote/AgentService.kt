package com.agrocast.remote

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Keeps the gimbal agent running in the background (a foreground service with a small,
 * permanent notification, which is how Android allows that). The agent itself is Python:
 * agrocast_bootstrap.start() runs until stop() and applies its own updates.
 */
class AgentService : Service() {
    private var worker: Thread? = null
    private var wake: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Agrocast Remote", NotificationManager.IMPORTANCE_LOW))
        }
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
                                             PendingIntent.FLAG_IMMUTABLE)
        val n: Notification = (if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL)
                               else @Suppress("DEPRECATION") Notification.Builder(this))
            .setContentTitle("Agrocast Remote")
            .setContentText("Camera control is running")
            .setSmallIcon(android.R.drawable.ic_menu_compass)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        else startForeground(1, n)
        wake = (getSystemService(POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "agrocast:agent").apply { acquire() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (worker?.isAlive != true) {
            worker = Thread({
                if (!Python.isStarted()) Python.start(AndroidPlatform(this))
                try {
                    Python.getInstance().getModule("agrocast_bootstrap").callAttr("start", filesDir.absolutePath)
                } catch (e: Exception) {
                    android.util.Log.e("AgrocastRemote", "agent stopped", e)
                }
            }, "agrocast-agent").apply { start() }
        }
        return START_STICKY          // Android restarts it if it ever gets killed
    }

    override fun onDestroy() {
        try { Python.getInstance().getModule("agrocast_bootstrap").callAttr("stop") } catch (e: Exception) {}
        wake?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "agrocast"

        fun isPaired(ctx: Context) = File(ctx.filesDir, "agent.json").exists()

        fun start(ctx: Context) {
            if (!isPaired(ctx)) return
            val i = Intent(ctx, AgentService::class.java)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, AgentService::class.java))
        }
    }
}
