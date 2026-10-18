package com.agrocast.remote

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Remote switched on (or the app updated): start camera control by itself. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED -> AgentService.start(context)
        }
    }
}
