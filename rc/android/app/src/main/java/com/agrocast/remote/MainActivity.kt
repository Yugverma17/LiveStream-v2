package com.agrocast.remote

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.InputFilter
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject

/**
 * One screen. Not paired yet: type the 8-digit code from the Agrocast portal.
 * Paired: a big status line ("Connected - Drone 1") and nothing to do.
 */
class MainActivity : Activity() {
    private val ui = Handler(Looper.getMainLooper())
    private lateinit var status: TextView
    private lateinit var detail: TextView
    private lateinit var codeBox: LinearLayout
    private lateinit var code: EditText
    private lateinit var connect: Button

    private val bootstrap get() = Python.getInstance().getModule("agrocast_bootstrap")
    private val stateDir get() = filesDir.absolutePath

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Python.isStarted()) Python.start(AndroidPlatform(this))

        val dark = Color.parseColor("#0A0D10")
        val green = Color.parseColor("#3DDC84")
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(dark)
            setPadding(48, 48, 48, 48)
        }
        root.addView(TextView(this).apply {
            text = "Agrocast Remote"
            setTextColor(green)
            textSize = 26f
            typeface = Typeface.DEFAULT_BOLD
            setOnLongClickListener { confirmUnpair(); true }      // hidden: start over with a new code
        })
        status = TextView(this).apply { setTextColor(Color.WHITE); textSize = 22f; setPadding(0, 32, 0, 8) }
        detail = TextView(this).apply { setTextColor(Color.parseColor("#8B98A5")); textSize = 15f }
        root.addView(status)
        root.addView(detail)

        codeBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(0, 32, 0, 0) }
        codeBox.addView(TextView(this).apply {
            text = "Type the 8-digit code from the Agrocast portal\n(Set up your drones → MK15 remote → Get pairing code)"
            setTextColor(Color.parseColor("#8B98A5")); textSize = 15f
        })
        code = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_NUMBER
            filters = arrayOf(InputFilter.LengthFilter(9))
            textSize = 30f
            gravity = Gravity.CENTER
            setTextColor(Color.WHITE)
            hint = "1234 5678"
            setHintTextColor(Color.parseColor("#444C55"))
        }
        connect = Button(this).apply { text = "Connect"; textSize = 18f; setOnClickListener { pair() } }
        codeBox.addView(code)
        codeBox.addView(connect)
        root.addView(codeBox)
        setContentView(root)
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    override fun onPause() {
        super.onPause()
        ui.removeCallbacksAndMessages(null)
    }

    /** Show what the agent reports, once a second. */
    private fun refresh() {
        val s = try { JSONObject(bootstrap.callAttr("status", stateDir).toString()) } catch (e: Exception) { null }
        val state = s?.optString("state") ?: "starting"
        if (state == "unpaired") {
            status.text = "Not set up yet"
            detail.text = ""
            codeBox.visibility = View.VISIBLE
        } else {
            codeBox.visibility = View.GONE
            status.text = s?.optString("message") ?: "Starting..."
            status.setTextColor(Color.parseColor(if (state == "connected") "#3DDC84" else "#F5A623"))
            detail.text = "Runs in the background and starts by itself when the remote is switched on." +
                (s?.optString("version")?.takeIf { it.isNotEmpty() }?.let { "\nSoftware $it" } ?: "")
            AgentService.start(this)
        }
        ui.postDelayed({ refresh() }, 1000)
    }

    private fun pair() {
        val typed = code.text.toString()
        connect.isEnabled = false
        status.text = "Checking the code..."
        Thread {
            val res = try { JSONObject(bootstrap.callAttr("pair", stateDir, typed).toString()) } catch (e: Exception) {
                JSONObject().put("ok", false).put("message", "Something went wrong: ${e.message}")
            }
            ui.post {
                connect.isEnabled = true
                if (res.optBoolean("ok")) {
                    code.setText("")
                    AgentService.start(this)
                    askToKeepRunning()
                } else {
                    status.text = res.optString("message")
                }
            }
        }.start()
    }

    /** One "Allow": Android then doesn't stop the app in the background. */
    private fun askToKeepRunning() {
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        if (Build.VERSION.SDK_INT >= 23 && !pm.isIgnoringBatteryOptimizations(packageName)) {
            try {
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                     Uri.parse("package:$packageName")))
            } catch (e: Exception) { /* some builds don't offer it; the service still runs */ }
        }
    }

    private fun confirmUnpair() {
        android.app.AlertDialog.Builder(this)
            .setTitle("Set up again?")
            .setMessage("This remote forgets its drone. You'll need a new code from the portal.")
            .setPositiveButton("Set up again") { _, _ ->
                AgentService.stop(this)
                bootstrap.callAttr("unpair", stateDir)
            }
            .setNegativeButton("Cancel", null)
            .show()
    }
}
