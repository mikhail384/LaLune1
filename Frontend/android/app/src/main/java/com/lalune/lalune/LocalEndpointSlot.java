// SPDX-License-Identifier: Apache-2.0
package com.lalune.lalune;

import java.io.Closeable;
import java.io.IOException;

/**
 * Staging seam: owns LOCAL endpoint handles only. No Android, network, process,
 * TUN, or guard operations. Do not pass the platform's VPN interface here.
 * Live replacement is disabled; only ColdPublication is wired into cold startup. A core can be started/stopped
 * by an unscoped owner outside this service.
 */
public final class LocalEndpointSlot<T extends Closeable> {
    /**
     * Cold-start ownership handoff used by LaLuneVpnService. The synchronous installer is
     * only an assignment to an already-owned local field, never an OS/network operation.
     * Revocation is serialized with this assignment. No live replacement is enabled.
     */
    public static final class ColdPublication {
        public static final class Ticket { private Ticket() {} }
        private Ticket allowed;
        public synchronized Ticket begin() { return allowed=new Ticket(); }
        public synchronized boolean isCurrent(Ticket t) { return t!=null && t==allowed; }
        public synchronized boolean publish(Ticket t, Runnable install) {
            if (!isCurrent(t)) return false;
            allowed=null;
            install.run();
            return true;
        }
        public synchronized void revoke() { allowed=null; }
    }

    public static final class Session { private Session() {} }
    public static final class Candidate { private Candidate() {} }
    public interface LocalUse<R> { void use(R handle) throws IOException; }
    private Session owner;
    private Candidate pending;
    private long lastGeneration;
    private T current;

    /** Transfers ownership of initial on success. Never changes an active slot. */
    public synchronized Session open(T initial) {
        if (owner != null || initial == null) throw new IllegalStateException("slot not empty or handle absent");
        owner = new Session(); current = initial; pending = null; lastGeneration = -1;
        return owner;
    }

    /** Caller supplies a *confirmed* new generation. No retry loop here. */
    public synchronized Candidate reserve(Session session, long generation) {
        if (session == null || owner != session || generation <= lastGeneration) return null;
        lastGeneration = generation;
        return pending = new Candidate();
    }

    /**
     * Caller transfers exclusive ownership of an independently ready local
     * candidate. On rejection it is closed. Cannot replace a protected TUN.
     */
    public boolean adopt(Candidate token, T next) {
        if (next == null) return false;
        final boolean accepted;
        final T retire;
        synchronized (this) {
            if (next == current) throw new IllegalArgumentException("candidate must be independently owned");
            accepted = token != null && pending == token && owner != null;
            if (accepted) { retire=current; current=next; pending=null; }
            else retire=next;
        }
        closeQuietly(retire);
        return accepted;
    }

    /** Any pending callback can be cancelled without closing the in-use endpoint. */
    public synchronized void cancel(Candidate token) {
        if (token != null && pending == token) pending=null;
    }

    /** A bounded, nonblocking local operation only. Never wait for network or re-enter the slot. */
    public synchronized boolean use(Session session, LocalUse<T> action) throws IOException {
        if (session == null || owner != session || current == null) return false;
        action.use(current); return true;
    }

    /** No new callback for this session can be accepted after Stop returns. */
    public void stop(Session session) {
        final T retire;
        synchronized (this) {
            if (session == null || owner != session) return;
            owner=null; pending=null; retire=current; current=null;
        }
        closeQuietly(retire);
    }

    private static void closeQuietly(Closeable c) {
        if (c != null) try { c.close(); } catch (IOException ignored) { }
    }
}
