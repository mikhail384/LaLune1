// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

import java.io.Closeable;
import java.io.IOException;

/**
 * Owns only the optional guard descriptor; cannot close the working VPN TUN.
 * A late factory result is closed when Stop, Revoke, or policy change
 * invalidated its generation. Android itself controls routing side effects.
 */
public final class LocalGuardLease<T extends Closeable> {
    public interface Allowed { boolean test(); }
    public interface Factory<R> { R make(); }
    private final Object factorySerial = new Object();
    private long epoch;
    private T held;

    public synchronized boolean isHeld() { return held != null; }

    public boolean ensure(Allowed allowed, Factory<T> factory) {
        final long ticket;
        synchronized (this) { ticket = epoch; }
        synchronized (factorySerial) {
            synchronized (this) {
                if (ticket != epoch || !allowed.test()) return false;
                if (held != null) return true;
            }
            // Never hold the ownership lock while asking the OS for a resource.
            final T candidate = factory.make();
            if (candidate == null) return false;
            boolean keep = false;
            try {
                synchronized (this) {
                    if (ticket != epoch || !allowed.test()) return false;
                    held = candidate;
                    keep = true;
                    return true;
                }
            } finally { if (!keep) closeQuietly(candidate); }
        }
    }

    /** Invalidate pending acquisitions but do not drop an existing guard. */
    public synchronized void cancelPending() { epoch++; }

    public void clear() {
        final T old;
        synchronized (this) { epoch++; old = held; held = null; }
        closeQuietly(old);
    }

    private static void closeQuietly(Closeable c) {
        if (c != null) try { c.close(); } catch (IOException ignored) { }
    }
}
