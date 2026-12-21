import { forwardRef, memo, useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { ActivityIndicator, Linking, StyleSheet, View } from 'react-native';
import { WebView } from 'react-native-webview';
import { mapUrl } from '../api';
import { useApp } from '../AppContext';

// The view only ever shows the map page. Once it is up, a link tapped inside it (the "Leaflet" and
// map-tiles attribution) opens in the phone's browser instead of replacing the map with no way back.
// While a page is loading everything loads in place, so a redirect on the way to the map still works.
const keepInMap = (loaded) => (req) => {
  if (!loaded.current || req.isTopFrame === false || req.url.startsWith(mapUrl()) || !/^https?:/i.test(req.url)) return true;
  Linking.openURL(req.url).catch(() => {});
  return false;
};

// The map is web/embed.html served by the Zasya server, so the app and the
// website share one map implementation. We drive it via window.zasya.* calls.
// The home screen's props (selected, insets, user, onView, onMapTap, onMapDrag) are all optional:
// without them nothing new is sent, so the report screen's pick map works as before. Calls the
// server's map page may not have yet (an older server) are guarded with `window.zasya.fn &&`.
// onFailed(cause): the map page couldn't be loaded: 'network' (no answer: no connection, or the
// page never got going) or 'http' (the server answered with an error); onFailed(null) once it is up
// again or loading anew. `reload()` (on the ref) loads it from scratch.
const READY_TIMEOUT_MS = 20000; // the page arrived but never said "ready" (a script didn't load)
const LeafletMap = memo(forwardRef(function LeafletMap({
  issues, selected, insets, user, onSelect, onPick, onPickClamped, onView, onMapTap, onMapDrag, onFailed, a11yHidden, style,
}, ref) {
  const { C, theme } = useApp();
  const web = useRef(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const [loadKey, setLoadKey] = useState(0); // a new key mounts a new view: a clean start for a page that failed
  const loaded = useRef(false); // the map page is up (said "ready"); false again while a page loads
  const readyTimer = useRef(null);
  const queue = useRef([]);
  const sigRef = useRef('');    // the pins the page has (see the issues effect)
  // Initial theme comes from the URL; later changes are pushed without reloading.
  const [initialTheme] = useState(theme);

  const run = useCallback((js) => {
    if (ready && web.current) web.current.injectJavaScript(`${js}; true;`);
    else queue.current.push(js);
  }, [ready]);

  const onFailedRef = useRef(onFailed);
  onFailedRef.current = onFailed;
  const failedRef = useRef(false);
  const fail = useCallback((cause) => {
    clearTimeout(readyTimer.current);
    loaded.current = false;
    failedRef.current = true;
    setReady(false);
    setFailed(true);
    onFailedRef.current?.(cause);
  }, []);
  useEffect(() => () => clearTimeout(readyTimer.current), []);

  useImperativeHandle(ref, () => ({
    reload: () => {
      clearTimeout(readyTimer.current);
      failedRef.current = false;
      setFailed(false);
      onFailedRef.current?.(null); // loading again: the map's own spinner shows until it is up or fails
      setLoadKey((k) => k + 1);
    },
    setView: (lat, lng, zoom) => run(`zasya.setView(${+lat}, ${+lng}, ${zoom ? +zoom : 'undefined'})`),
    setUser: (lat, lng, acc) => run(`zasya.setUser(${+lat}, ${+lng}, ${+acc || 20})`),
    setPick: (lat, lng, max) => run(`zasya.setPick(${+lat}, ${+lng}, ${+max || 100})`),
    // An older map page has no fitBounds: centre on the box instead.
    fitBounds: (s, w, n, e, maxZoom) => run(`window.zasya.fitBounds ? zasya.fitBounds(${+s}, ${+w}, ${+n}, ${+e}, ${maxZoom ? +maxZoom : 'undefined'}) : zasya.setView(${(s + n) / 2}, ${(w + e) / 2})`),
  }), [run]);

  useEffect(() => {
    if (!ready) return;
    queue.current.forEach((js) => web.current?.injectJavaScript(`${js}; true;`));
    queue.current = [];
  }, [ready]);

  useEffect(() => { run(`zasya.setTheme(${JSON.stringify(theme)})`); }, [theme, run]);

  useEffect(() => {
    if (!issues) return;
    // Only send what the map needs. fix_pending: an open pin gets a small dot (a fix photo is being
    // checked); a map page from before it ignores the field.
    const slim = issues.map(({ id, lat, lng, status, report_count, fix_pending }) => (
      { id, lat, lng, status, report_count, fix_pending: !!fix_pending }
    ));
    // The same pins in another order (a new sort, a refresh, a like) need no rebuild of the map.
    const sig = slim.map((i) => `${i.id}:${i.status}:${i.report_count}:${i.lat}:${i.lng}:${i.fix_pending ? 1 : 0}`).sort().join('|');
    if (sig === sigRef.current) return;
    sigRef.current = sig;
    run(`zasya.setIssues(${JSON.stringify(slim)})`);
  }, [issues, run]);

  // How much of the map the search bar and the list sheet cover. Before the selection, so the
  // page knows the free band before it reveals a newly selected pin.
  useEffect(() => {
    if (!insets) return;
    const o = { top: Math.round(insets.top), bottom: Math.round(insets.bottom), view: Math.round(insets.view) };
    run(`window.zasya.setInsets && zasya.setInsets(${JSON.stringify(o)})`);
  }, [insets?.top, insets?.bottom, insets?.view, run]); // eslint-disable-line react-hooks/exhaustive-deps

  // The highlighted pin (null: none). `undefined` means this map has no selection at all.
  useEffect(() => {
    if (selected === undefined) return;
    const n = (v) => (v == null ? 'null' : +v);
    run(`window.zasya.setSelected && zasya.setSelected(${n(selected?.id)}, ${n(selected?.lat)}, ${n(selected?.lng)})`);
  }, [selected === undefined, selected?.id, selected?.lat, selected?.lng, run]); // eslint-disable-line react-hooks/exhaustive-deps

  // The phone's position, from props, so the marker comes back after the page reloads.
  useEffect(() => {
    if (!user) return;
    run(`zasya.setUser(${+user.lat}, ${+user.lng}, ${+user.acc || 20})`);
  }, [user?.lat, user?.lng, user?.acc, run]); // eslint-disable-line react-hooks/exhaustive-deps

  const onMessage = (e) => {
    let msg;
    try { msg = JSON.parse(e.nativeEvent.data); } catch { return; }
    if (msg.type === 'ready') {
      clearTimeout(readyTimer.current);
      loaded.current = true;
      failedRef.current = false;
      setReady(true);
      setFailed(false);
      onFailedRef.current?.(null);
    } else if (msg.type === 'select') onSelect?.(msg.id, msg.lat, msg.lng); // older pages send no lat/lng
    else if (msg.type === 'view') onView?.(msg.bbox, msg.zoom);
    else if (msg.type === 'mapTap') onMapTap?.();
    else if (msg.type === 'mapDrag') onMapDrag?.();
    else if (msg.type === 'pick') {
      onPick?.(msg.lat, msg.lng);
      if (msg.clamped) onPickClamped?.();
    }
  };

  return (
    <View
      style={[styles.wrap, { backgroundColor: C.fill }, style]}
      accessibilityElementsHidden={!!a11yHidden}
      importantForAccessibility={a11yHidden ? 'no-hide-descendants' : 'auto'}
    >
      <WebView
        key={loadKey}
        ref={web}
        source={{ uri: `${mapUrl()}?theme=${initialTheme}` }}
        onMessage={onMessage}
        onLoadStart={() => { clearTimeout(readyTimer.current); loaded.current = false; sigRef.current = ''; setReady(false); }}
        // The map page didn't come (no connection, the server answered 4xx/5xx, or it arrived but
        // never got going): the screen says so (onFailed) instead of an error page or an endless
        // spinner. A failed view is covered below, so a server's error page never shows.
        onError={() => fail('network')}
        onHttpError={(e) => {
          if (e.nativeEvent.statusCode < 400) return;
          web.current?.stopLoading();
          fail('http');
        }}
        onLoadEnd={() => {
          clearTimeout(readyTimer.current);
          if (loaded.current || failedRef.current) return; // up already, or already said why not
          readyTimer.current = setTimeout(() => { if (!loaded.current && !failedRef.current) fail('network'); }, READY_TIMEOUT_MS);
        }}
        renderError={() => <View style={[StyleSheet.absoluteFill, { backgroundColor: C.fill }]} />}
        onShouldStartLoadWithRequest={keepInMap(loaded)}
        // iOS may end the page's process while the app is in the background: load the map again
        // instead of leaving a blank view (the issues and theme are sent again once it is ready).
        onContentProcessDidTerminate={() => { loaded.current = false; sigRef.current = ''; web.current?.reload(); }}
        originWhitelist={['*']}
        javaScriptEnabled
        domStorageEnabled
        setSupportMultipleWindows={false}
        style={{ flex: 1, backgroundColor: C.fill }}
      />
      {failed && <View style={[StyleSheet.absoluteFill, { backgroundColor: C.fill }]} />}
      {!ready && !failed && (
        <View style={styles.loading} pointerEvents="none">
          <ActivityIndicator color={C.accent} />
        </View>
      )}
    </View>
  );
}));

export default LeafletMap;

const styles = StyleSheet.create({
  wrap: { flex: 1, overflow: 'hidden' },
  loading: { ...StyleSheet.absoluteFillObject, alignItems: 'center', justifyContent: 'center' },
});
