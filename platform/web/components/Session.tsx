"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, type User } from "@/lib/api";

interface SessionState {
  user: User | null;
  loading: boolean;
  refresh: () => Promise<void>;
}

const SessionContext = createContext<SessionState>({ user: null, loading: true, refresh: async () => {} });

export function useSession() {
  return useContext(SessionContext);
}

const PUBLIC = new Set(["/login"]);

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const pathname = usePathname();
  const router = useRouter();

  const refresh = useCallback(async () => {
    try {
      setUser(await api.me());
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useEffect(() => {
    if (!loading && !user && !PUBLIC.has(pathname)) router.replace(`/login?next=${encodeURIComponent(pathname)}`);
  }, [loading, user, pathname, router]);

  return <SessionContext.Provider value={{ user, loading, refresh }}>{children}</SessionContext.Provider>;
}

export function TopBar() {
  const { user, refresh } = useSession();
  const router = useRouter();
  const pathname = usePathname();

  async function signOut() {
    await api.logout().catch(() => undefined);
    await refresh();
    router.replace("/login");
  }

  const link = (href: string, label: string) => (
    <Link href={href} aria-current={pathname === href ? "page" : undefined}>
      {label}
    </Link>
  );

  return (
    <header className="topbar">
      <Link href="/" className="brand">
        SVAGA
      </Link>
      <span className="tagline">Generated apps that pass their own tests before you get them</span>
      {user && (
        <nav aria-label="Main" className="nav">
          {link("/", "New run")}
          {link("/runs", "History")}
          {user.role === "admin" && link("/admin", "Admin")}
          <span className="meta">{user.email}</span>
          <button type="button" className="secondary" onClick={signOut}>
            Sign out
          </button>
        </nav>
      )}
    </header>
  );
}
