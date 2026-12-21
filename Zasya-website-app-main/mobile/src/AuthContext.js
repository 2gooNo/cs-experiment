import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { AppState } from 'react-native';
import * as api from './api';
import { googleSignIn as googleBrowserSignIn } from './google';

const Ctx = createContext(null);

// Reporting, sending a fix photo ("it's fixed") and liking need a signed-in account with a confirmed
// email that no moderator has blocked. Browsing and reporting a photo or a whole post stay anonymous
// (device id only).
export const canReport = (user) => !!user && !!user.email_verified && !user.banned;
export const canLike = canReport;
// An account from before the terms of use (or App Review's, made on the command line) agrees to
// them once before reporting or liking (forms.js useTermsGate); the server checks it again.
export const needsTerms = (user) => !!user && user.terms_accepted === false;

// Who is signed in. `hasSession` is true as soon as a stored token exists, even before
// GET /api/auth/me has answered (e.g. when the app starts offline); `user` is the account.
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [hasSession, setHasSession] = useState(false);
  const gen = useRef(0);       // bumped on sign-in/out so a late /me answer can't undo it
  const inflight = useRef(null);

  const forget = useCallback(() => {
    gen.current += 1;
    inflight.current = null;
    setUser(null);
    setHasSession(false);
  }, []);

  // Re-reads the account (e.g. after the email was confirmed in the browser). Resolves to the
  // user, or null when signed out; rejects with ApiError('network') when the server can't be reached.
  const refresh = useCallback(() => {
    if (!api.hasSession()) {
      forget();
      return Promise.resolve(null);
    }
    if (!inflight.current) {
      const my = gen.current;
      const p = api.me()
        .then((u) => {
          if (my === gen.current) setUser(u);
          return u;
        })
        .catch((e) => {
          if (e.code === 'auth_required') return null; // api.js already dropped the token
          throw e;
        })
        .finally(() => { if (inflight.current === p) inflight.current = null; });
      inflight.current = p;
    }
    return inflight.current;
  }, [forget]);

  useEffect(() => {
    api.setSessionLostHandler(forget);
    api.restoreSession().then((found) => {
      setHasSession(found);
      if (found) refresh().catch(() => {});
    });
    // Coming back to the app (often from the confirmation email): pick up the new state.
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active' && api.hasSession()) refresh().catch(() => {});
    });
    return () => {
      sub.remove();
      api.setSessionLostHandler(null);
    };
  }, [forget, refresh]);

  const signIn = useCallback(async (identifier, password) => {
    const u = await api.login(identifier, password);
    gen.current += 1;
    inflight.current = null;
    setUser(u);
    setHasSession(true);
    return u;
  }, []);

  const signedIn = useCallback((u) => {
    gen.current += 1;
    inflight.current = null;
    setUser(u);
    setHasSession(true);
    return u;
  }, []);

  // Google (google.js): resolves to null (closed), { user } (signed in), or { signup, ticket, verifier }
  // for someone new, who then picks a username (googleFinish). Rejects like the other sign-ins.
  const googleSignIn = useCallback(async () => {
    const out = await googleBrowserSignIn();
    if (out?.user) signedIn(out.user);
    return out;
  }, [signedIn]);

  const googleFinish = useCallback(async ({ ticket, verifier }, username) => (
    signedIn(await api.googleFinish(ticket, verifier, username))
  ), [signedIn]);

  const signOut = useCallback(async () => {
    await api.logout();
    forget();
  }, [forget]);

  // Rejects (and keeps the session) when the password is wrong or the server can't be reached.
  // `password` null: an account made with Google, which has none.
  const deleteAccount = useCallback(async (password) => {
    await api.deleteAccount(password);
    forget();
  }, [forget]);

  // Agrees to the terms of use and the privacy policy (see needsTerms). Rejects like any request.
  const acceptTerms = useCallback(async () => {
    const my = gen.current;
    const u = await api.acceptTerms();
    if (my === gen.current) setUser(u);
    return u;
  }, []);

  // Shows everyone's reports again (the account's blocks are removed).
  const unblockAll = useCallback(async () => {
    const my = gen.current;
    await api.unblockAll();
    if (my === gen.current) setUser((u) => (u ? { ...u, blocked_count: 0 } : u));
  }, []);

  const value = useMemo(
    () => ({ user, hasSession, signIn, googleSignIn, googleFinish, signOut, refresh, deleteAccount, acceptTerms, unblockAll }),
    [user, hasSession, signIn, googleSignIn, googleFinish, signOut, refresh, deleteAccount, acceptTerms, unblockAll],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export const useAuth = () => useContext(Ctx);
