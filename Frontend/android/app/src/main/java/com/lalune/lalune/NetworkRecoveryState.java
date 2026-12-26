// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

import java.util.Objects;

/**
 * Tracks the app's OS default network, without changing protocol or credentials.
 * A recovering link is not reported healthy until the active tunnel receives data.
 * This intentionally never restarts a core or starts an authentication flow.
 */
public final class NetworkRecoveryState {
    public enum Phase { UNKNOWN, WAITING, RECOVERING, READY }

    private Object network;
    private Phase phase = Phase.UNKNOWN;
    private boolean observed;
    private long rxBaseline;

    public synchronized void reset() {
        network = null;
        phase = Phase.UNKNOWN;
        observed = false;
        rxBaseline = 0;
    }

    /** Initial snapshot outside the callback: avoid overwriting newer events. */
    public synchronized boolean noInitialNetwork(long received) {
        if (observed || network != null) return false;
        observed = true;
        rxBaseline = received;
        phase = Phase.WAITING;
        return true;
    }

    public synchronized boolean available(Object id, long received) {
        Objects.requireNonNull(id);
        if (Objects.equals(network, id)) return false;
        network = id;
        // A new default may be a VPN, so wait for its capabilities before
        // making a decision. A handoff is not evidence of healthy data flow.
        phase = observed ? Phase.WAITING : Phase.UNKNOWN;
        rxBaseline = received;
        return true;
    }

    public synchronized boolean capabilities(Object id, boolean physical,
                                               boolean usable, long received) {
        if (!Objects.equals(network, id)) return false;
        final Phase before = phase;
        if (!physical) {
            // The app sees a VPN default, not the physical network. Don't
            // claim an outage or attempt to override the platform selection.
            phase = Phase.UNKNOWN;
            observed = false;
        } else if (!usable) {
            observed = true;
            phase = Phase.WAITING;
            rxBaseline = received;
        } else {
            if (before == Phase.WAITING) {
                rxBaseline = received;
                phase = Phase.RECOVERING;
            } else if (before == Phase.UNKNOWN) {
                phase = Phase.READY;
            }
            observed = true;
        }
        return phase != before;
    }

    public synchronized boolean lost(Object id, long received) {
        if (!Objects.equals(network, id)) return false;
        network = null;
        if (!observed) {
            // A VPN default was not a reliable physical-network observation.
            return false;
        }
        phase = Phase.WAITING;
        rxBaseline = received;
        return true;
    }

    public synchronized Phase phase(long received) {
        if (phase == Phase.RECOVERING && received > rxBaseline) phase = Phase.READY;
        return phase;
    }
}
