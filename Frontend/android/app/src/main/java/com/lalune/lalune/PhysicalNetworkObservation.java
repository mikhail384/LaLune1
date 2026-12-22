// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

import java.util.HashMap;
import java.util.Map;
import java.util.Objects;

/**
 * An advisory observation of physical network callbacks only.
 * Never selects a network, binds a socket, starts a core or authorizes a connection.
 * A physical transport is not proof of Internet or tunnel connectivity.
 */
public final class PhysicalNetworkObservation {
    public enum State { UNKNOWN, ABSENT, PRESENT }
    private enum Evidence { PENDING, INELIGIBLE, ELIGIBLE }
    private final Map<Object, Evidence> networks = new HashMap<>();
    private boolean observed;

    public synchronized State available(Object id) {
        networks.putIfAbsent(Objects.requireNonNull(id), Evidence.PENDING);
        return state();
    }

    public synchronized State capabilities(Object id, boolean eligible) {
        // Ignore capabilities from a network that is no longer observed.
        if (networks.containsKey(id)) {
            networks.put(id, eligible ? Evidence.ELIGIBLE : Evidence.INELIGIBLE);
            observed = true;
        }
        return state();
    }

    public synchronized State lost(Object id) {
        Evidence old = networks.remove(id);
        if (old == Evidence.ELIGIBLE || old == Evidence.INELIGIBLE) observed = true;
        return state();
    }

    public synchronized State state() {
        if (networks.containsValue(Evidence.ELIGIBLE)) return State.PRESENT;
        if (networks.containsValue(Evidence.PENDING) || !observed) return State.UNKNOWN;
        return State.ABSENT;
    }
}

