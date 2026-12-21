import * as Crypto from 'expo-crypto';
import { useEffect, useState } from 'react';
import { Platform } from 'react-native';
import * as WebBrowser from 'expo-web-browser';
import { ApiError, getMeta, googleRedeem, googleStartUrl } from './api';

// Sign in with Google. The server runs the whole exchange with Google (server/google_auth.py); the
// app only opens its start page in the phone's browser (an ASWebAuthenticationSession on iOS, a
// Custom Tab on Android), which closes when the server sends it to RETURN_URL?ticket=... The ticket
// works only with the PKCE verifier made here, which never leaves the app until it is redeemed.
const RETURN_URL = 'zasya://google'; // app.json "scheme"

// Not offered in the iPhone app yet: the App Store asks an app that offers Google sign-in to offer
// Sign in with Apple as well. The website and the Android app have it.
export const googleInApp = Platform.OS !== 'ios';

// Whether to show "Continue with Google": in this app (googleInApp), and only while the server has
// it set up (/api/meta sign_in.google). Asked once per app start.
let serverHasGoogle = null;

export function useGoogleAvailable() {
  const [on, setOn] = useState(serverHasGoogle);
  useEffect(() => {
    if (!googleInApp || serverHasGoogle !== null) return undefined;
    let live = true;
    getMeta()
      .then((m) => {
        serverHasGoogle = !!m?.sign_in?.google;
        if (live) setOn(serverHasGoogle);
      })
      .catch(() => {});
    return () => { live = false; };
  }, []);
  return googleInApp && !!on;
}

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

function base64url(bytes) {
  let out = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const n = (bytes[i] << 16) | ((bytes[i + 1] ?? 0) << 8) | (bytes[i + 2] ?? 0);
    out += B64[(n >> 18) & 63] + B64[(n >> 12) & 63];
    if (i + 1 < bytes.length) out += B64[(n >> 6) & 63];
    if (i + 2 < bytes.length) out += B64[n & 63];
  }
  return out;
}

// Resolves to null when the person closed the browser, { user } when signed in, or
// { signup: { email, username }, ticket, verifier } for someone new (AuthContext.googleFinish next).
// Rejects with ApiError: google_failed / google_off / account_banned (the server's result),
// google_expired, network...
export async function googleSignIn() {
  const verifier = base64url(Crypto.getRandomBytes(32));
  const digest = await Crypto.digestStringAsync(Crypto.CryptoDigestAlgorithm.SHA256, verifier, {
    encoding: Crypto.CryptoEncoding.BASE64,
  });
  const challenge = digest.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const result = await WebBrowser.openAuthSessionAsync(googleStartUrl(challenge), RETURN_URL);
  if (result.type !== 'success' || !result.url) return null;
  const ticket = /[?&]ticket=([A-Za-z0-9_-]+)/.exec(result.url)?.[1];
  if (!ticket) {
    const error = /[?&]error=([a-z_]+)/.exec(result.url)?.[1] || 'failed';
    if (error === 'cancelled') return null;
    throw new ApiError(error, 0, error === 'banned' ? 'account_banned' : `google_${error}`);
  }
  const out = await googleRedeem(ticket, verifier);
  return out.signup ? { signup: out.signup, ticket, verifier } : out;
}
