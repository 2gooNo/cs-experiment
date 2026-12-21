import Constants from 'expo-constants';

// Where the Zasya server lives.
//  Release builds (__DEV__ false: EAS preview/production, `expo export`): EXPO_PUBLIC_API_URL only,
//    and it must be an https:// address. eas.json sets it per build profile (https://zasya.mn).
//    Without one the app shows a configuration error instead of quietly trying localhost.
//  Development (`expo start`):
//    1. EXPO_PUBLIC_API_URL when set (Android emulator: http://10.0.2.2:8000)
//    2. the computer running `expo start`, port 8000
//    3. localhost
const PLACEHOLDER = 'YOUR-DOMAIN'; // eas.json's stand-in until the server has a real address

// Returns { url, error }. `error` is null, 'missing' or 'not_https' (release builds only).
function resolveApiUrl() {
  const fromEnv = (process.env.EXPO_PUBLIC_API_URL || '').trim().replace(/\/+$/, '');
  const configured = fromEnv && !fromEnv.includes(PLACEHOLDER) ? fromEnv : '';
  if (!__DEV__) {
    if (!configured) return { url: '', error: 'missing' };
    if (!/^https:\/\/[^/\s]+/i.test(configured)) return { url: '', error: 'not_https' };
    return { url: configured, error: null };
  }
  if (configured) return { url: configured, error: null };
  const hostUri = Constants.expoConfig?.hostUri; // e.g. "192.168.1.20:8081"
  if (hostUri) {
    const host = hostUri.split(':')[0];
    if (host && !host.includes('exp.direct')) return { url: `http://${host}:8000`, error: null };
  }
  return { url: 'http://localhost:8000', error: null };
}

const resolved = resolveApiUrl();
export const API_URL = resolved.url;
export const CONFIG_ERROR = resolved.error; // App.js shows a full-screen notice instead of the app
export const NEARBY_RADIUS_M = 40;   // "is this the same issue?" search radius
export const MAX_PIN_ADJUST_M = 100; // how far the user may drag the pin from the GPS fix
export const FIX_MAX_DISTANCE_M = 100; // a fix photo is taken within this distance of the issue (the server checks it too)
