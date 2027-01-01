// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune

/**
 * Availability-only guard for the known framework API incompatibility.
 * This never starts a VPN, calls the missing API, or substitutes a transport.
 */
internal object AndroidVpnStartupCompatibility {
    private const val TOTS_MIN_API_FOR_THIS_BUILD = 30
    internal const val UNSUPPORTED_TOTS =
        "ToTS в этой сборке не поддерживается на Android ниже 11. Подключение не запущено."

    fun refusal(api: Int, protocol: String): String? =
        if (api < TOTS_MIN_API_FOR_THIS_BUILD && protocol.equals("ToTS", ignoreCase = true)) {
            UNSUPPORTED_TOTS
        } else {
            null
        }

    fun canPublishRefusal(
        connected: Boolean,
        state: String,
        serviceConnected: Boolean,
        serviceConfigId: Long,
    ): Boolean =
        !connected && !serviceConnected && serviceConfigId == 0L &&
            state in setOf("disconnected", "error")
}
