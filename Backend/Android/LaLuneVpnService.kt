// SPDX-License-Identifier: Apache-2.0
//
// VpnService с TUN + UDP-мост к ядру CSQTT.
//
// package = com.lalune.lalune — тот же, что у MainActivity и Backend.
//
// Порядок подключения:
//   1. Ядро запускается Backend'ом до startForegroundService.
//   2. Ждём 3 подряд строки статистики с «Активных: N>0».
//   3. Сразу поднимаем TUN + UDP-мост и считаем соединение установленным.
//      Отдельной HTTP-проверки работоспособности туннеля больше нет.
//
// Уведомление: отдельный тикер каждые 2 сек обновляет notification,
// чтобы статистика (Активных / Трафик) не "застывала".

package com.lalune.lalune

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.IpPrefix
import android.net.Network
import android.net.NetworkCapabilities
import android.net.LocalServerSocket
import android.net.VpnService
import android.os.Build
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.system.ErrnoException
import android.system.Os
import android.system.OsConstants
import android.system.StructPollfd
import android.util.Log
import androidx.core.content.ContextCompat
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.io.FileDescriptor
import java.io.RandomAccessFile
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

class LaLuneVpnService : VpnService() {

    companion object {
        private const val TAG = "LaLune-VPN"
        private const val CHANNEL_ID = "lalune_vpn"
        private const val NOTIFICATION_ID = 1
        private const val ACTION_STOP = "com.lalune.lalune.STOP_FROM_NOTIFICATION"
        private const val CORE_PORT = 52230
        private const val DEFAULT_TUN_IP = "10.66.67.12"
        private const val DEFAULT_DNS_1 = "8.8.8.8"
        private const val DEFAULT_DNS_2 = "8.8.4.4"
        private const val MTU = 1300
        private const val ROVS_MTU = 1040
        private const val REQUIRED_ACTIVE_TICKS = 3
        private const val LOG_POLL_MS = 500L
        private const val TUN_RETRY_DELAY_MS = 1_000L
        /** Периодичность обновления уведомления (2 сек). */
        private const val NOTIFICATION_TICK_MS = 2_000L

        /**
         * Сообщения состояния. UI на ConnectionPage показывает «Туннель спит»
         * по точному совпадению, поэтому строки живут здесь.
         */
        const val MESSAGE_CONNECTED = "Подключено"
        const val MESSAGE_SLEEPING = "Туннель спит"
        const val MESSAGE_REATTACHING = "Возвращаю туннель"
        const val MESSAGE_NETWORK_WAITING = "Ожидание сети"
        const val MESSAGE_NETWORK_RECOVERING = "Восстанавливаю соединение"

        const val ACTION_STATUS = "com.lalune.lalune.VPN_STATUS"
        const val ACTION_SETTINGS_CHANGED = "com.lalune.lalune.SETTINGS_CHANGED"
        const val SETTING_AUTO_SLEEP = "androidAutoSleepTunnel"
        const val ACTION_LOG = "com.lalune.lalune.VPN_LOG"
        const val EXTRA_CONNECTED = "connected"
        const val EXTRA_STATE = "state"
        const val EXTRA_MESSAGE = "message"
        const val EXTRA_LOG_LINE = "line"
        const val EXTRA_LOG_CORE = "core"

        /**
         * Process-wide snapshot of the last published VPN state. A freshly
         * created Backend (after a restart) reads it so it does not report
         * "disconnected" while the tunnel is actually up.
         */
        /**
         * Real tunnel traffic for the current connection (bytes that passed the TUN
         * device in each direction). Reset by every new connection; read by
         * `/vpn/stats` so the UI can account traffic per subscription.
         */
        val tunTxBytes = java.util.concurrent.atomic.AtomicLong(0)
        val tunRxBytes = java.util.concurrent.atomic.AtomicLong(0)

        data class TotsWorkers(val active: Int = 0, val target: Int = 0,
            val workspace: Int = 0, val max: Int = 0, val reported: Boolean = false)
        @Volatile var snapshotTotsWorkers = TotsWorkers()
            private set
        private val totsWorkersPattern = Regex("""\b(workers(?:_target|_max|_vk_workspace)?)=(\d+)\b""")
        private val totsAnsiPattern = Regex("\\u001B\\[[0-?]*[ -/]*[@-~]")

        @Volatile var snapshotConnected: Boolean = false
        @Volatile var snapshotTunnelSleeping: Boolean = false
        @Volatile var snapshotActiveSessions: Int = 0
        @Volatile var snapshotSessionId: String = ""
        @Volatile var snapshotConfigId: Long = 0
        /** Протокол активного профиля: WDTToR работает на своём порту. */
        @Volatile var snapshotProtocol: String = ""
        @Volatile var snapshotState: String = "disconnected"
        @Volatile var snapshotMessage: String = ""
        @Volatile private var activeService: LaLuneVpnService? = null

        fun killSwitch(context: Context): Boolean =
            context.getSharedPreferences("vpn_policy", Context.MODE_PRIVATE).getBoolean("kill", false)

        fun setKillSwitch(context: Context, enabled: Boolean) {
            context.getSharedPreferences("vpn_policy", Context.MODE_PRIVATE).edit()
                .putBoolean("kill", enabled).apply()
            activeService?.let {
                if (!enabled) it.guardLease.cancelPending()
                if (!enabled && it.guardLease.isHeld) {
                    if (it.isRunning) it.clearGuard() else it.stopFlow()
                }
                else it.tunnelUpdates.trySend(Unit)
            }
        }

        fun probeTunnelLatency(configId: Long): Long? = activeService?.measureLatency(configId)

        fun notifyStatus(
            ctx: Context,
            connected: Boolean,
            state: String = if (connected) "connected" else "disconnected",
            message: String = if (connected) "Подключено" else "",
        ) {
            val i = Intent(ACTION_STATUS).apply {
                setPackage(ctx.packageName)
                putExtra(EXTRA_CONNECTED, connected)
                putExtra(EXTRA_STATE, state)
                putExtra(EXTRA_MESSAGE, message)
            }
            ctx.sendBroadcast(i)
        }

        fun notifyLog(ctx: Context, line: String, core: Boolean = false) {
            val i = Intent(ACTION_LOG).apply {
                setPackage(ctx.packageName)
                putExtra(EXTRA_LOG_LINE, line)
                putExtra(EXTRA_LOG_CORE, core)
            }
            ctx.sendBroadcast(i)
        }
    }

    @Volatile private var detectedTunIP: String? = null
    @Volatile private var detectedDNS: String? = null
    @Volatile private var activeSessions: Int = 0
    @Volatile private var consecutiveActiveTicks: Int = 0
    @Volatile private var trafficMB: String = "0.00"
    @Volatile private var connectionState: String = "disconnected"
    @Volatile private var connectionMessage: String = ""

    private var vpnInterface: ParcelFileDescriptor? = null
    private var udpSocket: DatagramSocket? = null
    private var packetTransport: ParcelFileDescriptor? = null
    private var packetReader: Job? = null
    private var coreReady = false
    private var packetRuntime: JSONObject? = null
    // Serialized on tunnelMutex. Keep the loopback proxy alive across screen
    // sleep/re-attach; the TUN bridge is recreated with each interface.
    private var soarProxy: Long = 0
    private var soarTun: Long = 0
    @Volatile private var isRunning = false
    @Volatile private var tunEstablished = false
    @Volatile private var tunnelGeneration = 0L

    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private val tunnelMutex = Mutex()
    private val tunnelUpdates = Channel<Unit>(Channel.CONFLATED)
    private val sleepReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            tunnelUpdates.trySend(Unit)
        }
    }
    @Volatile private var stopping = false
    private val networkRecovery = NetworkRecoveryState()
    @Volatile private var networkCallback: ConnectivityManager.NetworkCallback? = null
    /** Последнее прочитанное значение Auto-sleep; нужно тикеру для самопроверки. */
    @Volatile private var autoSleepEnabled = true
    private lateinit var coreManager: CoreManager
    private val latencyProbe = TunnelLatencyProbe()
    private var tunAddress: String? = null
    private var notificationTickerJob: Job? = null
    private var flowJob: Job? = null
    private val bridgeJobs = mutableListOf<Job>()

    override fun onCreate() {
        super.onCreate()
        coreManager = CoreManager(this)
        activeService = this
        autoSleepEnabled = readRoutingSettings().optBoolean(SETTING_AUTO_SLEEP, true)
        startForegroundCompat()
        ContextCompat.registerReceiver(this, sleepReceiver, IntentFilter().apply {
            addAction(Intent.ACTION_SCREEN_OFF)
            addAction(Intent.ACTION_SCREEN_ON)
            addAction(ACTION_SETTINGS_CHANGED)
        }, ContextCompat.RECEIVER_NOT_EXPORTED)
        scope.launch {
            for (update in tunnelUpdates) {
                while (isActive && !reconcileTunnel()) delay(TUN_RETRY_DELAY_MS)
            }
        }
        notifyLog(this, "[VPN] service created")
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            "START" -> if (!isRunning && !stopping && !revocationRequested) {
                endingAfterGuardFailure = false
                val startTicket = packetAdmission.begin()
                notifyLog(this, "[VPN] START received; configId=$snapshotConfigId")
                isRunning = true
                snapshotTunnelSleeping = false
                publishState("connecting", false, "Подключение")
                val guardReady = holdTraffic()
                if (revocationRequested || stopping) return START_NOT_STICKY
                if (snapshotProtocol.equals(CoreManager.PROTO_TOTS, ignoreCase = true) && killSwitch(this) &&
                    (!guardReady || !guardLease.isHeld)) {
                    // This packet core is launched only in startFlow, unlike some other protocols.
                    // Do not continue unprotected or claim that a failed guard blocks OS traffic.
                    isRunning = false
                    packetAdmission.revoke()
                    publishState("error", false, "Kill Switch: защита недоступна, ToTS не запущен")
                    // START_NOT_STICKY controls future scheduling, not the current foreground service.
                    // A newer startId may already be queued; do not terminate its foreground session.
                    if (stopSelfResult(startId)) {
                        endingAfterGuardFailure = true
                        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
                    }
                    return START_NOT_STICKY
                }
                startFlow(startTicket)
                startNetworkMonitoring()
            }
            "STOP", ACTION_STOP -> {
                endingAfterGuardFailure = false
                stopFlow()
            }
        }
        return START_STICKY
    }

    // Observe the existing application's default network. Never select a
    // different network, launch a core, or request provider authorization.
    // The local TUN stays in place during an outage, respecting Kill Switch.
    // Observe physical Wi-Fi/cellular/Ethernet independently of the app-visible
    // VPN default. Diagnostic only: this must not drive reconciliation,
    // start a core, bind traffic, or change Kill Switch.
    private val physicalObservationLock = Any()
    private var physicalCallback: ConnectivityManager.NetworkCallback? = null

    private fun startPhysicalObservation(manager: ConnectivityManager) {
        val observation = PhysicalNetworkObservation()
        val callback = object : ConnectivityManager.NetworkCallback() {
            private var last = PhysicalNetworkObservation.State.UNKNOWN

            private fun observe(update: () -> PhysicalNetworkObservation.State) {
                synchronized(physicalObservationLock) {
                    if (physicalCallback !== this || !isRunning || stopping) return
                    val next = update()
                    if (next != last) {
                        last = next
                        notifyLog(this@LaLuneVpnService, "[VPN] physical transport: ${next.name}")
                    }
                }
            }

            override fun onAvailable(network: Network) = observe { observation.available(network) }

            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                val eligible = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                    caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) &&
                    !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) &&
                    (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ||
                        caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET))
                observe { observation.capabilities(network, eligible) }
            }

            override fun onLost(network: Network) = observe { observation.lost(network) }
        }
        synchronized(physicalObservationLock) { physicalCallback = callback }
        try {
            val request = android.net.NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
                .build()
            manager.registerNetworkCallback(request, callback)
        } catch (_: Exception) {
            synchronized(physicalObservationLock) {
                if (physicalCallback === callback) physicalCallback = null
            }
            runCatching { manager.unregisterNetworkCallback(callback) }
            notifyLog(this, "[VPN] Physical transport observation unavailable")
        }
    }

    private fun stopPhysicalObservation() {
        val callback = synchronized(physicalObservationLock) {
            physicalCallback.also { physicalCallback = null }
        }
        if (callback != null) {
            runCatching {
                getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(callback)
            }
        }
    }

    private fun startNetworkMonitoring() {
        stopNetworkMonitoring()
        val manager = getSystemService(ConnectivityManager::class.java) ?: return
        val callback = object : ConnectivityManager.NetworkCallback() {
            private fun relevant() = networkCallback === this && isRunning && !stopping

            override fun onAvailable(network: Network) {
                if (relevant() && networkRecovery.available(network, tunRxBytes.get())) {
                    tunnelUpdates.trySend(Unit)
                }
            }

            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                if (!relevant()) return
                val physical = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) &&
                    !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
                // Do not require Android's public validation probe: a local
                // owner-managed endpoint may be reachable without it.
                val usable = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                if (networkRecovery.capabilities(network, physical, usable, tunRxBytes.get())) {
                    tunnelUpdates.trySend(Unit)
                }
            }

            override fun onLost(network: Network) {
                if (relevant() && networkRecovery.lost(network, tunRxBytes.get())) {
                    tunnelUpdates.trySend(Unit)
                }
            }
        }
        networkCallback = callback
        try {
            manager.registerDefaultNetworkCallback(callback)
            if (manager.activeNetwork == null &&
                networkRecovery.noInitialNetwork(tunRxBytes.get())) {
                tunnelUpdates.trySend(Unit)
            }
        } catch (_: Exception) {
            // Monitoring is advisory. If the OS cannot provide it, preserve
            // the existing tunnel behavior rather than blocking connections.
            stopNetworkMonitoring()
            notifyLog(this, "[VPN] Network monitoring unavailable")
        }
        startPhysicalObservation(manager)
    }

    private fun stopNetworkMonitoring() {
        stopPhysicalObservation()
        val callback = networkCallback
        networkCallback = null
        if (callback != null) {
            runCatching {
                getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(callback)
            }
        }
        networkRecovery.reset()
    }

    private var endingAfterGuardFailure = false
    private val packetAdmission = LocalEndpointSlot.ColdPublication()
    @Volatile private var revocationRequested = false
    private val guardLease = LocalGuardLease<ParcelFileDescriptor>()

    // Replace the VPN before closing the failed transport. No packet reader
    // is attached to this interface. The core itself must be able to retry.
    private fun holdTraffic(): Boolean {
        if (!killSwitch(this) || stopping || revocationRequested) return false
        val acquired = guardLease.ensure(
            { !stopping && !revocationRequested && killSwitch(this) },
            {
                runCatching {
                    Builder().setSession("LaLune · Kill Switch")
                        .addAddress("192.0.2.1", 32).addRoute("0.0.0.0", 0)
                        .addAddress("fd00:1::1", 128).addRoute("::", 0)
                        .addDisallowedApplication(packageName).establish()
                }.getOrNull()
            },
        )
        if (!acquired && !stopping && !revocationRequested && killSwitch(this))
            notifyLog(this, "[VPN] Не удалось включить блокировку трафика")
        return acquired
    }

    private fun clearGuard() {
        guardLease.clear()
    }

    private fun onTunnelFailure() {
        if (!isRunning || stopping) return
        if (!holdTraffic()) return stopFlow()
        isRunning = false
        packetAdmission.revoke()
        stopNetworkMonitoring()
        flowJob?.cancel()
        notificationTickerJob?.cancel()
        scope.launch {
            tunnelMutex.withLock { releaseSessionLocked() }
            withContext(Dispatchers.Main) {
                if (!stopping && !isRunning) publishState("error", false, "Kill Switch · Трафик заблокирован")
            }
        }
    }

    private fun startFlow(startTicket: LocalEndpointSlot.ColdPublication.Ticket) {
        Log.d(TAG, "startFlow")
        // Empty during counter reset, so a concurrent reader cannot associate
        // a previous session ID with the next session's counters.
        snapshotSessionId = ""
        tunTxBytes.set(0)
        tunRxBytes.set(0)
        snapshotActiveSessions = 0
        snapshotTotsWorkers = TotsWorkers()
        activeSessions = 0
        trafficMB = "0.00"
        snapshotSessionId = java.util.UUID.randomUUID().toString()
        flowJob?.cancel()
        flowJob = scope.launch {
            val runtimeFile = File(filesDir, "la-lune/tots_runtime.json")
            packetRuntime = try {
                if (runtimeFile.exists()) JSONObject(runtimeFile.readText()) else null
            } catch (e: Exception) {
                Log.e(TAG, "invalid packet core runtime")
                notifyLog(this@LaLuneVpnService, "[VPN] invalid packet core runtime")
                null
            }
            if (packetRuntime != null) {
                val started = tunnelMutex.withLock {
                    if (!isRunning || stopping || revocationRequested) return@withLock false
                    val runtime = packetRuntime!!
                    val soarConfig = runtime.optJSONObject("soarConfig")
                    if (soarConfig != null) {
                        runCatching { SoarNative.start(soarConfig.toString(), 0) }
                            .getOrDefault(0).also { soarProxy = it; coreReady = it != 0L }
                        coreReady
                    } else {
                        startPacketCoreLocked(runtime, startTicket).also { coreReady = it }
                    }
                }
                if (started) {
                    tunnelUpdates.trySend(Unit)
                } else if (isRunning && !stopping && !revocationRequested) {
                    publishState("error", false, "Не удалось запустить $snapshotProtocol")
                    withContext(Dispatchers.Main) { onTunnelFailure() }
                }
            } else {
                val logsFile = File(filesDir, "la-lune/logs.log")
                watchLogsAndManageTunnel(logsFile)
            }
        }
        startNotificationTicker()
    }

    /**
     * Периодически обновляет уведомление — чтобы статистика
     * (Активных / Трафик) не застывала в одном значении.
     */
    private fun startNotificationTicker() {
        notificationTickerJob?.cancel()
        notificationTickerJob = scope.launch {
            while (isActive && isRunning) {
                delay(NOTIFICATION_TICK_MS)
                // ACTION_SCREEN_ON/OFF can be lost (Doze, OEM background
                // limits, receiver registration races). Comparing the real
                // power state with what we published makes the tunnel recover
                // on its own instead of staying "asleep" with the screen on.
                val shouldSleep = autoSleepEnabled && !isDeviceInteractive()
                if (shouldSleep != snapshotTunnelSleeping ||
                    connectionMessage == MESSAGE_NETWORK_WAITING ||
                    connectionMessage == MESSAGE_NETWORK_RECOVERING ||
                    snapshotProtocol.equals(Backend.PROTO_SOAR, ignoreCase = true)) {
                    tunnelUpdates.trySend(Unit)
                }
                updateNotification()
            }
        }
    }

    /** Screen on (or interactive) according to the system. */
    private fun isDeviceInteractive(): Boolean =
        getSystemService(PowerManager::class.java)?.isInteractive ?: true

    private suspend fun watchLogsAndManageTunnel(logsFile: File) = withContext(Dispatchers.IO) {
        var lastOffset = 0L
        Log.d(TAG, "watching ${logsFile.absolutePath}")

        while (isRunning) {
            if (logsFile.exists()) {
                try {
                    RandomAccessFile(logsFile, "r").use { file ->
                        if (file.length() < lastOffset) lastOffset = 0L
                        file.seek(lastOffset)
                        while (file.filePointer < file.length()) {
                            val lineStart = file.filePointer
                            val latin1 = file.readLine() ?: break
                            val lineEnd = file.filePointer
                            // Leave a partially written final line for the next poll.
                            if (lineEnd == file.length() && lineEnd > lineStart) {
                                file.seek(lineEnd - 1)
                                val complete = file.read() == '\n'.code
                                file.seek(lineEnd)
                                if (!complete) {
                                    file.seek(lineStart)
                                    break
                                }
                            }
                            lastOffset = lineEnd
                            val line = String(latin1.toByteArray(Charsets.ISO_8859_1), Charsets.UTF_8)
                            if (line.isBlank()) continue

                            coreManager.parseTunconf(line)?.let { (ip, dns) ->
                                detectedTunIP = ip
                                detectedDNS = dns
                            }

                            coreManager.parseStats(line)?.let { (active, traffic) ->
                                activeSessions = active
                                snapshotActiveSessions = active
                                trafficMB = String.format("%.2f", traffic)
                                updateNotification()

                                if (consecutiveActiveTicks < REQUIRED_ACTIVE_TICKS && isRunning) {
                                    if (active > 0) {
                                        consecutiveActiveTicks++
                                        if (consecutiveActiveTicks == 1) {
                                            publishState("checking", false, "Проверка")
                                        }
                                    } else {
                                        consecutiveActiveTicks = 0
                                        publishState("connecting", false, "Подключение")
                                    }
                                }
                            }
                        }
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "read log: ${e.message}")
                }
            }

            if (consecutiveActiveTicks >= REQUIRED_ACTIVE_TICKS) {
                tunnelMutex.withLock {
                    if (isRunning && !coreReady) {
                        coreReady = true
                        tunnelUpdates.trySend(Unit)
                    }
                }
            }

            delay(LOG_POLL_MS)
        }
    }

    private fun publishState(state: String, connected: Boolean, message: String) {
        val changed = state != connectionState || message != connectionMessage
        connectionState = state
        connectionMessage = message
        snapshotConnected = connected
        snapshotState = state
        snapshotMessage = message
        if (changed || connected) {
            notifyStatus(this, connected, state, message)
            updateNotification()
        }
    }

    private fun readRoutingSettings(): JSONObject {
        return try {
            val file = File(filesDir, "la-lune/settings.json")
            CoreManager.effectiveSettings(if (file.exists()) JSONObject(file.readText()) else JSONObject(), snapshotProtocol)
        } catch (e: Exception) {
            Log.w(TAG, "Unable to read routing settings: ${e.message}")
            JSONObject()
        }
    }

    private fun parseIpPrefix(entry: String): Pair<InetAddress, Int> {
        val value = normalizeIpPrefix(entry)
        val separator = value.lastIndexOf('/')
        require(separator > 0 && separator < value.lastIndex) { "invalid IP/CIDR: $entry" }
        val address = InetAddress.getByName(value.substring(0, separator))
        val prefixLength = value.substring(separator + 1).toInt()
        val maxPrefixLength = if (address.address.size == 4) 32 else 128
        require(prefixLength in 0..maxPrefixLength) { "invalid prefix length: $entry" }
        return address to prefixLength
    }

    private fun normalizeIpPrefix(entry: String): String {
        val value = entry.trim()
        require(value.isNotEmpty()) { "empty IP" }
        if (value.contains('/')) return value
        return value + if (value.contains(':')) "/128" else "/32"
    }

    private suspend fun reconcileTunnel(): Boolean = tunnelMutex.withLock {
        if (!isRunning || !coreReady) return@withLock true
        val routing = readRoutingSettings()
        val autoSleep = !killSwitch(this) && routing.optBoolean(SETTING_AUTO_SLEEP, true)
        autoSleepEnabled = autoSleep
        val interactive = isDeviceInteractive()

        if (autoSleep && !interactive) {
            if (!snapshotTunnelSleeping) {
                snapshotTunnelSleeping = true
                teardownTunnelOnlyLocked("screen off")
                if (isRunning) publishState("connected", true, MESSAGE_SLEEPING)
            }
            return@withLock true
        }

        // Screen is on (or auto-sleep is off): the tunnel must not stay in the
        // sleep state, even when an earlier reattach attempt failed.
        if (snapshotTunnelSleeping) {
            snapshotTunnelSleeping = false
            if (isRunning) publishState("connected", true, MESSAGE_REATTACHING)
        }

        val networkPhase = networkRecovery.phase(tunRxBytes.get())
        if (networkPhase == NetworkRecoveryState.Phase.WAITING) {
            // Do not tear down the TUN or use a different underlying network.
            // Network callbacks will wake the same session when a default
            // physical network is available again.
            if (isRunning && snapshotConnected &&
                connectionMessage != MESSAGE_NETWORK_WAITING) {
                publishState("connected", true, MESSAGE_NETWORK_WAITING)
            }
            return@withLock true
        }

        if (tunEstablished && soarTun != 0L && !SoarTunNative.tunRunning(soarTun)) {
            publishState("error", false, "Мост TUN для Soar завершился")
            scope.launch(Dispatchers.Main) { onTunnelFailure() }
            return@withLock true
        }

        val readyMessage = if (networkPhase == NetworkRecoveryState.Phase.RECOVERING)
            MESSAGE_NETWORK_RECOVERING else MESSAGE_CONNECTED

        if (tunEstablished) {
            if (connectionMessage.isNotEmpty() && connectionMessage != readyMessage) {
                publishState("connected", true, readyMessage)
            }
            return@withLock true
        }

        if (!establishTunLocked(routing)) {
            if (isRunning && packetRuntime != null && !snapshotConnected) {
                publishState("error", false, "Не удалось создать TUN для $snapshotProtocol")
                scope.launch(Dispatchers.Main) { onTunnelFailure() }
                return@withLock true
            }
            // Keep retrying, but never report the tunnel as asleep while the
            // screen is on: the label must reflect that we are reattaching.
            if (isRunning && connectionMessage != MESSAGE_REATTACHING) {
                publishState("connected", true, MESSAGE_REATTACHING)
            }
            return@withLock false
        }
        snapshotTunnelSleeping = false
        if (isRunning) publishState("connected", true, readyMessage)
        true
    }

    private fun establishTunLocked(routing: JSONObject): Boolean {
        Log.d(TAG, "establishTun")

        teardownTunnelOnlyLocked("before establish")
        return try {
            val runtime = packetRuntime
            val isSoar = runtime?.optJSONObject("soarConfig") != null
            val usesPacketCore = runtime != null && !isSoar
            val isJorey = snapshotProtocol.equals(CoreManager.PROTO_JOREY, ignoreCase = true)
            val tunIP = if (usesPacketCore) runtime!!.optString("virtualIp", DEFAULT_TUN_IP) else detectedTunIP ?: DEFAULT_TUN_IP
            val transport = if (usesPacketCore) checkNotNull(packetTransport) else null
            val isRovs = snapshotProtocol.equals(CoreManager.PROTO_ROVS, ignoreCase = true)
            val tunMtu = when {
                runtime != null -> runtime.optInt("mtu", MTU).coerceIn(576, 1400)
                isRovs -> minOf(MTU, ROVS_MTU)
                else -> MTU
            }
            if (isRovs) notifyLog(this, "[VPN] RoVS TUN MTU=$tunMtu")
            val dnsList = if (isSoar) listOf("198.18.0.1") else if (isJorey) listOf("1.1.1.1") else {
                (detectedDNS ?: "$DEFAULT_DNS_1,$DEFAULT_DNS_2")
                    .split(",").map { it.trim() }.filter { it.isNotEmpty() }
            }

            val builder = Builder()
                .setSession(if (runtime != null) "LaLune · $snapshotProtocol" else "LaLune")
                .setMtu(tunMtu)
                .addAddress(tunIP, 32)

            val configuredIps = routing.optString("ipRoutingIps", "")
                .lines()
                .map { it.trim() }
                .filter { it.isNotEmpty() && !it.startsWith("#") }
                .distinct()
            val ipMode = routing.optString("ipRoutingMode", "blacklist")
            // The SOCKS bridge maps domain names to virtual addresses. An IP
            // allow-list combined with this mapping would misroute traffic.
            if (isSoar && ipMode == "whitelist") return false
            if (ipMode == "whitelist") {
                // White list: only explicitly listed destination networks enter the VPN.
                configuredIps.forEach { entry ->
                    try {
                        val (address, prefixLength) = parseIpPrefix(entry)
                        builder.addRoute(address, prefixLength)
                    } catch (e: Exception) {
                        Log.w(TAG, "Invalid whitelist IP/CIDR '$entry': ${e.message}")
                    }
                }
                if (configuredIps.isEmpty()) {
                    Log.w(TAG, "IP whitelist is empty: no destination IP routes will be added")
                }
            } else {
                builder.addRoute(InetAddress.getByName("0.0.0.0"), 0)
                configuredIps.forEach { entry ->
                    try {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                            builder.excludeRoute(parseIpPrefix(entry).let { (address, prefixLength) -> IpPrefix(address, prefixLength) })
                        } else {
                            Log.w(TAG, "IP blacklist exclusions require Android 13+; cannot bypass '$entry' on this Android version")
                        }
                    } catch (e: Exception) {
                        Log.w(TAG, "Invalid blacklist IP/CIDR '$entry': ${e.message}")
                    }
                }
            }

            val appMode = routing.optString("androidAppRoutingMode", "blacklist")
            val appArray = routing.optJSONArray("androidVpnApps") ?: JSONArray()
            val selectedPackages = (0 until appArray.length())
                .mapNotNull { appArray.optString(it).takeIf { name -> name.isNotBlank() } }
                .filter { (!usesPacketCore && !isSoar) || it != packageName }
                .distinct()
            if (appMode == "whitelist") {
                // With an allow-list Android cannot simultaneously add the VPN
                // host to the disallow-list. Therefore at least one *other* app
                // must be allowed for ToTS; otherwise an empty allow-list means
                // "all apps" and the native transport would recurse into
                // its own TUN.
                if ((usesPacketCore || isSoar) && selectedPackages.isEmpty()) {
                    Log.e(TAG, "ToTS app whitelist is empty after excluding the LaLune package")
                    notifyLog(this@LaLuneVpnService, "[VPN] $snapshotProtocol: выберите хотя бы одно приложение для whitelist")
                    return false
                }
                var allowedCount = 0
                selectedPackages.forEach { packageName ->
                    try {
                        builder.addAllowedApplication(packageName)
                        allowedCount++
                    } catch (e: Exception) {
                        Log.w(TAG, "Cannot allow app '$packageName': ${e.message}")
                    }
                }
                if ((usesPacketCore || isSoar) && allowedCount == 0) {
                    Log.e(TAG, "ToTS app whitelist has no valid applications")
                    notifyLog(this@LaLuneVpnService, "[VPN] $snapshotProtocol: whitelist не содержит доступных приложений")
                    return false
                }
            } else {
                selectedPackages.forEach { packageName ->
                    try {
                        builder.addDisallowedApplication(packageName)
                    } catch (e: Exception) {
                        Log.w(TAG, "Cannot bypass app '$packageName': ${e.message}")
                    }
                }
            }

            if (dnsList.isEmpty()) {
                builder.addDnsServer(DEFAULT_DNS_1)
                builder.addDnsServer(DEFAULT_DNS_2)
            } else {
                dnsList.forEach { builder.addDnsServer(it) }
            }

            if (routing.optString("androidAppRoutingMode", "blacklist") != "whitelist") {
                try {
                    builder.addDisallowedApplication(packageName)
                } catch (e: Exception) {
                    Log.w(TAG, "addDisallowedApplication failed: ${e.message}")
                    // Our resolver socket must stay outside the VPN.
                    if (isSoar) return false
                }
            }

            builder.setBlocking(false)

            val iface = builder.establish() ?: run {
                Log.e(TAG, "establish() null — no VPN permission")
                return false
            }

            clearGuard()
            if (isSoar) {
                val handle = runCatching {
                    val port = SoarNative.port(soarProxy)
                    check(port in 1..65535)
                    SoarTunNative.startTun(iface.fd, tunMtu, port)
                }.getOrDefault(0L)
                if (handle == 0L) {
                    iface.close()
                    return false
                }
                soarTun = handle
                tunnelGeneration++
                vpnInterface = iface
                tunAddress = tunIP
                tunEstablished = true
                notifyLog(this, "[VPN] Soar TUN connected; TCP via local SOCKS5")
                return true
            }

            if (transport != null) {
                tunnelGeneration++
                vpnInterface = iface
                tunAddress = tunIP
                tunEstablished = true
                val generation = tunnelGeneration
                bridgeJobs += scope.launch {
                    readTun(iface, generation) { buf, size -> writePacket(transport, buf, size, datagram = true) }
                }
                notifyLog(this, "[VPN] $snapshotProtocol TUN connected; IP=$tunIP MTU=$tunMtu")
                return true
            }

            // WDTToR принимает сырые IP-пакеты на своём порту (--packet-port),
            // остальные ядра — на общем CORE_PORT.
            val bridgePort = if (snapshotProtocol.equals(CoreManager.PROTO_WDTT, ignoreCase = true)) {
                routing.optInt("wdttLocalPort", CORE_PORT).coerceIn(1024, 65535)
            } else {
                CORE_PORT
            }

            val socket = try {
                DatagramSocket().also { bridge ->
                    // UDP-мост к ядру обязан идти вне VPN, иначе получим рекурсию.
                    if (!protect(bridge)) Log.w(TAG, "protect(UDP bridge) returned false")
                    bridge.connect(InetAddress.getByName("127.0.0.1"), bridgePort)
                }
            } catch (e: Exception) {
                try { iface.close() } catch (_: Exception) {}
                Log.e(TAG, "setupSocket: ${e.message}", e)
                return false
            }

            tunnelGeneration++
            val generation = tunnelGeneration
            vpnInterface = iface
            udpSocket = socket
            tunAddress = tunIP
            tunEstablished = true
            Log.i(TAG, "TUN up: IP=$tunIP, UDP bridge to 127.0.0.1:$bridgePort")

            bridgeJobs += scope.launch {
                readTun(iface, generation) { buf, size ->
                    socket.send(DatagramPacket(buf, size))
                    true
                }
            }
            bridgeJobs += scope.launch { udpToTun(iface, socket, generation) }
            updateNotification()
            true
        } catch (e: Exception) {
            Log.e(TAG, "establishTun: ${e.message}", e)
            if (isRunning) holdTraffic()
            teardownTunnelOnlyLocked("establish failed")
            false
        }
    }

    /** Keep a packet-oriented endpoint alive across VpnService TUN generations.
     * The ToTS runner uses read/write and epoll on the supplied descriptor;
     * passing the real TUN would let its process keep the interface open. */
    private suspend fun startPacketCoreLocked(
        runtime: JSONObject,
        startTicket: LocalEndpointSlot.ColdPublication.Ticket,
    ): Boolean {
        // Cold start only. This is not permission to replace a working core or TUN.
        if (packetTransport != null || !packetAdmission.isCurrent(startTicket)) return false
        val joreyLink = runtime.optString("joreyLink").takeIf { it.isNotEmpty() }
        val protocol = if (joreyLink != null) CoreManager.PROTO_JOREY else CoreManager.PROTO_TOTS
        val localFd = FileDescriptor()
        val coreFd = FileDescriptor()
        var unpublished: ParcelFileDescriptor? = null
        var ok = false
        try {
            // Linux ABI on Android ARM and x86. SOCK_CLOEXEC became public at API 29.
            val cloexec = if (Build.VERSION.SDK_INT >= 29) OsConstants.SOCK_CLOEXEC else 0x80000
            Os.socketpair(OsConstants.AF_UNIX, OsConstants.SOCK_DGRAM or cloexec, 0, localFd, coreFd)
            if (Build.VERSION.SDK_INT >= 30) {
                Os.fcntlInt(localFd, OsConstants.F_SETFL, OsConstants.O_NONBLOCK)
            }
            val transport = ParcelFileDescriptor.dup(localFd)
            unpublished = transport
            val fdSocketName = "lalune-${UUID.randomUUID().toString().replace("-", "")}"
            val coreTunReady = CompletableDeferred<Boolean>()
            // Android 7 local sockets have close() but do not implement Closeable.
            val server = LocalServerSocket(fdSocketName)
            try {
                val jsonArgs = runtime.optJSONArray("args") ?: JSONArray()
                val args = MutableList(jsonArgs.length()) { jsonArgs.optString(it) }
                args += if (joreyLink == null) listOf("--tun-fd-socket", fdSocketName) else listOf(fdSocketName)
                if (!coreManager.startCore(protocol, args = args, joreyLink = joreyLink, onLog = { line ->
                        Log.i(TAG, line)
                        notifyLog(this, line, core = true)
                        val plain = totsAnsiPattern.replace(line, "")
                        if (joreyLink == null && (plain.contains("ToTS status", ignoreCase = true) ||
                                plain.contains("ToTS worker pool ready", ignoreCase = true) ||
                                plain.contains("ToTS Android TUN connected", ignoreCase = true))) {
                            val fields = totsWorkersPattern.findAll(plain)
                                .mapNotNull { match -> match.groupValues[2].toIntOrNull()?.let { match.groupValues[1] to it } }
                                .toMap()
                            fields["workers"]?.let { active ->
                                snapshotTotsWorkers = TotsWorkers(
                                    active,
                                    fields["workers_target"] ?: 0,
                                    fields["workers_vk_workspace"] ?: 0,
                                    fields["workers_max"] ?: 0,
                                    reported = true,
                                )
                                snapshotActiveSessions = active
                            }
                        }
                        when {
                            plain.contains("ToTS Android TUN connected", ignoreCase = true) ||
                                plain.startsWith("JOREY_TUN_READY ") -> coreTunReady.complete(true)
                            line.contains("[CORE] process exited") -> {
                                if (!coreTunReady.complete(false) && joreyLink != null && isRunning) {
                                    scope.launch(Dispatchers.Main) { onTunnelFailure() }
                                }
                            }
                            line.startsWith("Error:") -> coreTunReady.complete(false)
                        }
                    })) return false
                val handoff = scope.async {
                    val socket = server.accept()
                    try {
                        if (socket.peerCredentials.uid != android.os.Process.myUid()) {
                            throw IOException("unexpected packet core socket peer")
                        }
                        socket.setFileDescriptorsForSend(arrayOf(coreFd))
                        socket.outputStream.write(1)
                    } finally {
                        socket.close()
                    }
                }
                try {
                    if (withTimeoutOrNull(if (joreyLink == null) 15_000L else 25_000L) { handoff.await() } == null) {
                        throw IOException("$protocol did not request the packet descriptor")
                    }
                } finally {
                    handoff.cancel()
                }
            } finally {
                server.close()
            }
            if (withTimeoutOrNull(15_000) { coreTunReady.await() } != true) {
                throw IOException("$protocol did not confirm packet transport readiness")
            }
            // The core's ready ACK is local readiness, not proof of working remote workers.
            // Publish only to the same user-started generation; rejected candidates remain ours to close.
            if (!publishReadyLocalPacket(startTicket, transport)) return false
            unpublished = null
            packetReader = scope.launch { readFromPacketCore(transport) }
            ok = true
            return true
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            Log.e(TAG, "$protocol packet transport startup failed", e)
            notifyLog(this, "[VPN] $protocol packet transport startup failed: ${e.message.orEmpty()}")
            return false
        } finally {
            runCatching { unpublished?.close() }
            if (localFd.valid()) runCatching { Os.close(localFd) }
            if (coreFd.valid()) runCatching { Os.close(coreFd) }
            if (!ok) {
                coreManager.stopCore()
                closePacketTransportLocked()
            }
        }
    }

    private fun publishReadyLocalPacket(
        ticket: LocalEndpointSlot.ColdPublication.Ticket,
        candidate: ParcelFileDescriptor,
    ): Boolean = packetAdmission.publish(ticket) { packetTransport = candidate }

    private fun tunnelActive(generation: Long): Boolean =
        isRunning && tunEstablished && generation == tunnelGeneration

    private fun measureLatency(configId: Long): Long? = runBlocking {
        val (source, generation) = tunnelMutex.withLock {
            if (!tunnelActive(tunnelGeneration) || snapshotConfigId != configId) return@runBlocking null
            (tunAddress ?: return@runBlocking null) to tunnelGeneration
        }
        val elapsed = latencyProbe.measure(source) { packet ->
            runBlocking {
                tunnelMutex.withLock {
                    if (!tunnelActive(generation) || snapshotConfigId != configId) {
                        throw IOException("tunnel detached")
                    }
                    val transport = packetTransport
                    if (transport != null) {
                        if (!writePacket(transport, packet, packet.size, datagram = true)) throw IOException("transport busy")
                    } else {
                        val socket = udpSocket ?: throw IOException("transport missing")
                        socket.send(DatagramPacket(packet, packet.size))
                    }
                }
            }
        }
        elapsed.takeIf { tunnelActive(generation) && snapshotConfigId == configId }
    }

    // Nonblocking descriptors let a detach invalidate an old bridge without
    // leaving threads behind in a blocking read or write on that TUN.
    private fun waitForPacket(poll: Array<StructPollfd>): Boolean {
        if (Os.poll(poll, 250) == 0) return false
        if ((poll[0].revents.toInt() and OsConstants.POLLIN) == 0) {
            throw IOException("packet descriptor no longer readable")
        }
        return true
    }

    // Older Android lacks public fcntlInt. Apply Linux MSG_DONTWAIT per
    // datagram so the core endpoint stays blocking and TUN uses read/write.
    private val msgDontWait = 0x40

    private fun readPacket(fd: FileDescriptor, buf: ByteArray, datagram: Boolean = false): Int = try {
        if (datagram && Build.VERSION.SDK_INT < 30) {
            Os.recvfrom(fd, buf, 0, buf.size, msgDontWait, null)
        } else Os.read(fd, buf, 0, buf.size)
    } catch (e: ErrnoException) {
        if (e.errno == OsConstants.EAGAIN || e.errno == OsConstants.EINTR) 0 else throw e
    }

    private fun writePacket(fd: ParcelFileDescriptor, buf: ByteArray, size: Int, datagram: Boolean = false): Boolean = try {
        if (datagram && Build.VERSION.SDK_INT < 30) {
            Os.sendto(fd.fileDescriptor, buf, 0, size, msgDontWait, null, 0) == size
        } else Os.write(fd.fileDescriptor, buf, 0, size) == size
    } catch (e: ErrnoException) {
        if (e.errno == OsConstants.EAGAIN || e.errno == OsConstants.EINTR || e.errno == OsConstants.ENOBUFS) {
            false // Best effort, like the UDP bridge.
        } else throw e
    }

    private fun pollRead(fd: FileDescriptor): Array<StructPollfd> = arrayOf(StructPollfd().apply {
        this.fd = fd
        events = OsConstants.POLLIN.toShort()
    })

    private suspend fun readTun(
        iface: ParcelFileDescriptor,
        generation: Long,
        send: (ByteArray, Int) -> Boolean,
    ) {
        val fd = iface.fileDescriptor
        val poll = pollRead(fd)
        val buf = ByteArray(65535)
        try {
            while (tunnelActive(generation)) {
                if (!waitForPacket(poll)) continue
                if (!tunnelActive(generation)) break
                val n = readPacket(fd, buf)
                if (n > 0 && tunnelActive(generation) && send(buf, n)) tunTxBytes.addAndGet(n.toLong())
            }
        } catch (e: Exception) {
            if (tunnelActive(generation)) Log.w(TAG, "TUN -> core: ${e.message}")
        }
    }

    private suspend fun readFromPacketCore(transport: ParcelFileDescriptor) {
        val fd = transport.fileDescriptor
        val poll = pollRead(fd)
        val buf = ByteArray(65535)
        try {
            while (isRunning) {
                if (!waitForPacket(poll)) continue
                tunnelMutex.withLock {
                    if (!isRunning) return
                    val n = readPacket(fd, buf, datagram = true)
                    // Keep draining the core even with no TUN so it never stalls.
                    if (n > 0 && tunEstablished) vpnInterface?.let { writeToTun(it, buf, n) }
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (isRunning) Log.w(TAG, "ToTS -> TUN: ${e.message}")
        }
    }

    private fun writeToTun(iface: ParcelFileDescriptor, buf: ByteArray, n: Int) {
        if (!latencyProbe.consume(buf, n) && writePacket(iface, buf, n)) tunRxBytes.addAndGet(n.toLong())
    }

    private fun udpToTun(iface: ParcelFileDescriptor, socket: DatagramSocket, generation: Long) {
        val buf = ByteArray(65535)
        val packet = DatagramPacket(buf, buf.size)
        try {
            while (tunnelActive(generation)) {
                packet.length = buf.size
                socket.receive(packet)
                if (tunnelActive(generation)) writeToTun(iface, packet.data, packet.length)
            }
        } catch (e: Exception) {
            if (tunnelActive(generation)) Log.w(TAG, "UDP -> TUN: ${e.message}")
        }
    }

    private fun teardownTunnelOnlyLocked(reason: String) {
        if (tunEstablished || vpnInterface != null || udpSocket != null) {
            Log.i(TAG, "closing TUN only ($reason); core remains running")
        }
        tunnelGeneration++
        tunEstablished = false
        latencyProbe.cancel()
        tunAddress = null
        bridgeJobs.forEach { it.cancel() }
        bridgeJobs.clear()
        udpSocket?.close()
        udpSocket = null
        if (soarTun != 0L) {
            SoarTunNative.stopTun(soarTun)
            soarTun = 0L
        }
        runCatching { vpnInterface?.close() }
        vpnInterface = null
    }

    private fun closePacketTransportLocked() {
        packetReader?.cancel()
        packetReader = null
        runCatching { packetTransport?.close() }
        packetTransport = null
    }

    override fun onRevoke() {
        revocationRequested = true
        packetAdmission.revoke()
        guardLease.cancelPending()
        // An actual revoke (including replacement by another VPN) must never
        // get interpreted as a screen sleep and later re-establish the TUN.
        scope.launch(Dispatchers.Main) { stopFlow() }
    }

    private fun stopFlow() {
        if (stopping) return
        stopping = true
        packetAdmission.revoke()
        clearGuard()
        isRunning = false
        stopNetworkMonitoring()
        flowJob?.cancel()
        notificationTickerJob?.cancel()
        scope.launch {
            tunnelMutex.withLock { releaseSessionLocked() }
            withContext(Dispatchers.Main) {
                publishState("disconnected", false, "")
                ServiceCompat.stopForeground(this@LaLuneVpnService, ServiceCompat.STOP_FOREGROUND_REMOVE)
                stopSelf()
            }
        }
    }

    private fun releaseSessionLocked() {
        teardownTunnelOnlyLocked("service stop")
        if (packetRuntime != null) {
            if (packetRuntime?.optJSONObject("soarConfig") == null) coreManager.stopCore()
            runCatching { File(filesDir, "la-lune/tots_runtime.json").delete() }
        }
        if (soarProxy != 0L) {
            SoarNative.stop(soarProxy)
            soarProxy = 0L
        }
        closePacketTransportLocked()
        packetRuntime = null
        coreReady = false
        snapshotTunnelSleeping = false
        snapshotActiveSessions = 0
        snapshotTotsWorkers = TotsWorkers()
    }

    override fun onDestroy() {
        revocationRequested = true
        packetAdmission.revoke()
        isRunning = false
        stopNetworkMonitoring()
        clearGuard()
        unregisterReceiver(sleepReceiver)
        tunnelUpdates.close()
        scope.cancel()
        runBlocking { tunnelMutex.withLock { releaseSessionLocked() } }
        if (!endingAfterGuardFailure) publishState("disconnected", false, "")
        activeService = null
        snapshotSessionId = ""
        snapshotConfigId = 0
        super.onDestroy()
    }

    private fun totsNotificationText(workers: TotsWorkers, rx: Long, tx: Long): String {
        val count = when {
            !workers.reported -> "нет данных"
            workers.target > 0 -> "${workers.active}/${workers.target}"
            else -> workers.active.toString()
        }
        val mib = 1024.0 * 1024
        val traffic = String.format(java.util.Locale.ROOT, "↓ %.2f · ↑ %.2f МБ", rx / mib, tx / mib)
        return "Воркеры: $count · $traffic"
    }

    private fun buildNotification(): Notification {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(NotificationManager::class.java)
            if (mgr.getNotificationChannel(CHANNEL_ID) == null) {
                val ch = NotificationChannel(
                    CHANNEL_ID, "LaLune VPN", NotificationManager.IMPORTANCE_LOW
                )
                ch.setShowBadge(false)
                ch.lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                mgr.createNotificationChannel(ch)
            }
        }

        val openIntent = packageManager.getLaunchIntentForPackage(packageName)
        val openPending = PendingIntent.getActivity(
            this, 0, openIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        val stopIntent = Intent(this, LaLuneVpnService::class.java).apply {
            action = ACTION_STOP
        }
        val stopPending = PendingIntent.getService(
            this, 1, stopIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        val isTots = snapshotProtocol.equals(CoreManager.PROTO_TOTS, ignoreCase = true)
        val workers = snapshotTotsWorkers
        val text = when (connectionState) {
            "error" -> connectionMessage
            "checking" -> "Проверка"
            "connected" -> when {
                snapshotTunnelSleeping -> MESSAGE_SLEEPING
                connectionMessage == MESSAGE_NETWORK_WAITING ||
                    connectionMessage == MESSAGE_NETWORK_RECOVERING -> connectionMessage
                isTots -> totsNotificationText(workers, tunRxBytes.get(), tunTxBytes.get())
                else -> "Активных: $activeSessions | Трафик: $trafficMB МБ"
            }
            else -> "Подключение"
        }

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(if (isTots) "LaLune · ToTS" else "LaLune")
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentIntent(openPending)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .addAction(
                android.R.drawable.ic_menu_close_clear_cancel,
                "Отключить",
                stopPending
            )
            .build()
    }

    private fun updateNotification() {
        try {
            val mgr = getSystemService(NotificationManager::class.java)
            mgr.notify(NOTIFICATION_ID, buildNotification())
        } catch (e: Exception) {
            Log.w(TAG, "updateNotification: ${e.message}")
        }
    }

    private fun startForegroundCompat() {
        val n = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceCompat.startForeground(
                this, NOTIFICATION_ID, n,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
            )
        } else {
            startForeground(NOTIFICATION_ID, n)
        }
    }
}

