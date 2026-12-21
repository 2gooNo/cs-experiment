import Ionicons from '@expo/vector-icons/Ionicons';
import * as Location from 'expo-location';
import { useNetworkState } from 'expo-network';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AccessibilityInfo, ActivityIndicator, Alert, Animated, AppState, BackHandler, Keyboard, Linking, Pressable, StyleSheet,
  Text, useWindowDimensions, View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { listParams } from '../api';
import { useApp, useStyles } from '../AppContext';
import AppMenu from '../components/AppMenu';
import BottomSheet from '../components/BottomSheet';
import FiltersSheet from '../components/FiltersSheet';
import IssueList, { countText, IssueListHeader } from '../components/IssueList';
import { useDrafts } from '../drafts';
import LeafletMap from '../components/LeafletMap';
import QuickChips from '../components/QuickChips';
import SearchBar from '../components/SearchBar';
import { Eyebrow, LoadFailed, Sheet, SheetItem, useA11yPrefs } from '../components/ui';
import {
  boundsOf, EXTRA_SORTS, inBox, isRanked, LIST_CAP, PRIMARY_SORTS, sameBox,
} from '../filters';
import { F, radius } from '../theme';
import IssueScreen, { IssueHead } from './IssueScreen';

const HOME = [47.918, 106.917, 12]; // Ulaanbaatar, as the map page starts
const FIT_MAX_ZOOM = 15;
// The map's attribution line sits top-right just under the chips (embed.html: 2 px down, 14 px
// tall); the fully open sheet stops below it, so the line is never covered.
const ATTRIBUTION_H = 16;
const FULL_GAP = 8; // between the attribution and the fully open sheet

// The home screen: the map fills it; the search bar and quick chips float on top; the list (or one
// issue) sits in a sheet that peeks from the bottom. The map is mounted once and never unmounted
// (that would reload the map page).
//
// The list shows the loaded issues inside the map area the overlays leave free: below the chips and
// above the sheet at its lowest. That box doesn't depend on where the sheet is, so moving the sheet
// never changes the list.
export default function MapScreen({
  issues, issuesFor, meta, error, loading, refreshing, filters, applyFilters, selected, onSelect,
  onIssueLoaded, onIssueChanged, onRefresh, onRetry, onReport, onAddReport, onFixPhoto, onAccount, onDrafts,
}) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const { screenReader, reduceMotion } = useA11yPrefs();
  const insets = useSafeAreaInsets();
  const win = useWindowDimensions();

  const [snap, setSnap] = useState('peek');
  const [bbox, setBbox] = useState(null); // [s, w, n, e] of the free map area, once the map says
  const [fix, setFix] = useState(null);   // the phone's position after "my location"
  const [locating, setLocating] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [sortOpen, setSortOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [H, setH] = useState(0);
  const [topBottom, setTopBottom] = useState(0); // screen y of the chip row's bottom edge
  const [headH, setHeadH] = useState(96);        // the sheet's grip + header, as shown now
  const [listHeadH, setListHeadH] = useState(96); // ... with the list's header, at peek
  const [stackH, setStackH] = useState(104);
  const [homeReq, setHomeReq] = useState(0);
  const [mapFailed, setMapFailed] = useState(null); // null | 'network' | 'http': why the map page couldn't be loaded
  // The phone has no network (unknown counts as online: the requests will tell). On iOS a Wi-Fi
  // without internet still counts as a network, so "online" alone doesn't mean the internet works.
  const net = useNetworkState();
  const online = net.isConnected !== false && net.isInternetReachable !== false;
  // What a failed load tells people: no network at all; the server answered with an error; or no
  // answer while the phone has a network (a Wi-Fi without internet, a weak signal).
  const failCause = !online ? 'offline' : (mapFailed === 'http' || (error && error.code !== 'network')) ? 'server' : 'connect';

  const map = useRef(null);
  const translateY = useRef(new Animated.Value(0)).current;
  const snapRef = useRef(snap);
  const selectedRef = useRef(selected);
  const filtersRef = useRef(filters);
  const srRef = useRef(screenReader);
  snapRef.current = snap;
  selectedRef.current = selected;
  filtersRef.current = filters;
  srRef.current = screenReader;
  const pendingFit = useRef(null); // { mode: 'always' | 'ifNoneVisible', filters } until that list arrives
  const fittedFor = useRef(null);  // the filters whose list the map was just fitted to
  const countRef = useRef(null);
  const rowRefs = useRef(new Map()); // the list's rows on screen, by issue id
  const headTitleRef = useRef(null);
  const lastFor = useRef(null);
  const hFor = useRef(null);
  const focusDetail = useRef(false); // the detail was opened from the list: a screen reader goes to it
  const locatingRef = useRef(false);

  // The keyboard only ever shrinks the root, so the screen height is the largest root height seen
  // since the window size last changed: the sheet's snaps never jump when the keyboard opens.
  const winKey = `${win.width}x${win.height}`;
  const onRootLayout = (e) => {
    const h = Math.round(e.nativeEvent.layout.height);
    if (hFor.current !== winKey) { hFor.current = winKey; setH(h); } else setH((p) => Math.max(p, h));
  };

  // Always peek < half < full; nothing that depends on them renders before they exist.
  const heights = useMemo(() => {
    if (!H || !topBottom) return null;
    const peek = Math.round(headH + insets.bottom);
    const full = Math.max(Math.round(H - topBottom - ATTRIBUTION_H - FULL_GAP), peek + 2);
    let half = Math.min(Math.max(Math.round(H * 0.5), peek + 120), full - 80);
    half = Math.min(Math.max(half, peek + 1), full - 1);
    return { peek, half, full };
  }, [H, topBottom, headH, insets.bottom]);
  const snaps = screenReader ? ['peek', 'full'] : ['peek', 'half', 'full'];
  const listPeek = Math.round(listHeadH + insets.bottom);
  const mapInsets = useMemo(
    () => heights && ({ top: topBottom, bottom: Math.min(heights[snap], heights.half), view: listPeek }),
    [heights, snap, topBottom, listPeek],
  );

  // With a screen reader only peek and full are used (half would leave content off screen).
  useEffect(() => { if (screenReader && snap === 'half') setSnap('full'); }, [screenReader, snap]);

  const onHeaderLayout = useCallback((h) => {
    setHeadH(Math.round(h));
    // The list's box is measured with its header at peek only, so it never moves with the sheet.
    if (!selectedRef.current && snapRef.current === 'peek') setListHeadH(Math.round(h));
  }, []);

  const total = issues?.length ?? 0;
  const visible = useMemo(() => (!issues ? [] : bbox ? issues.filter((i) => inBox(i, bbox)) : issues), [issues, bbox]);
  const capped = total >= LIST_CAP;
  const ranked = isRanked(issuesFor || filters); // the order of the list on screen
  const selectedForMap = useMemo(
    () => (selected ? { id: selected.id, lat: selected.lat, lng: selected.lng } : null),
    [selected?.id, selected?.lat, selected?.lng], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const userFix = useMemo(() => (fix ? { lat: fix.lat, lng: fix.lng, acc: fix.acc } : undefined), [fix]);
  const cur = useRef(null); // the latest list values, for the callbacks below
  cur.current = { issues, issuesFor, visible, total };

  // ---- map moves
  const fitAll = useCallback(() => {
    const b = boundsOf(cur.current.issues);
    if (b) map.current?.fitBounds(...b, FIT_MAX_ZOOM);
  }, []);

  // ---- from the map
  const onView = useCallback((b) => setBbox((p) => (sameBox(p, b) ? p : b)), []);
  const onPinSelect = useCallback((id, lat, lng) => {
    Keyboard.dismiss();
    // Same handler as the selection, so the new insets and the selection reach the map together.
    if (snapRef.current === 'peek') setSnap(srRef.current ? 'full' : 'half');
    onSelect({ id, lat, lng });
  }, [onSelect]);
  const onRowSelect = useCallback((issue) => {
    focusDetail.current = true;
    onSelect(issue); // the snap stays
  }, [onSelect]);
  const onMapTap = useCallback(() => {
    Keyboard.dismiss();
    if (selectedRef.current) {
      onSelect(null);
      setSnap('peek');
    } else if (snapRef.current === 'half') setSnap('peek');
  }, [onSelect]);
  const onMapDrag = useCallback(() => Keyboard.dismiss(), []);

  // ---- filter changes (they close an open issue; reloads with the same filters never do)
  const applyPatch = useCallback((patch, fit) => {
    const next = { ...filtersRef.current, ...patch };
    filtersRef.current = next;
    if (selectedRef.current) onSelect(null);
    if (fit) pendingFit.current = { mode: fit, filters: next };
    applyFilters(next);
  }, [applyFilters, onSelect]);

  const onSearch = useCallback((q) => {
    if (q === filtersRef.current.q) return;
    applyPatch({ q });
  }, [applyPatch]);

  const onSubmitSearch = useCallback((q) => {
    Keyboard.dismiss();
    if (snapRef.current === 'peek') setSnap(srRef.current ? 'full' : 'half');
    if (q !== filtersRef.current.q) {
      applyPatch({ q }, 'ifNoneVisible');
      return;
    }
    // The typing debounce applied this search already.
    const c = cur.current, f = filtersRef.current;
    if (c.issues && c.issuesFor === f) {
      if (c.visible.length === 0 && c.total > 0) fitAll();
    } else if (pendingFit.current?.filters !== f) {
      // Its list is still loading: decide once it arrives.
      pendingFit.current = { mode: 'ifNoneVisible', filters: f };
    }
  }, [applyPatch, fitAll]);

  const onToggleOpen = useCallback(() => {
    applyPatch({ status: filtersRef.current.status === 'all' ? 'open' : 'all' });
  }, [applyPatch]);

  const onToggleTag = useCallback((tag) => {
    const { tags } = filtersRef.current;
    applyPatch({ tags: tags.includes(tag) ? tags.filter((x) => x !== tag) : [...tags, tag] });
  }, [applyPatch]);

  const onSort = (sort) => {
    setSortOpen(false);
    if (sort !== filtersRef.current.sort) applyPatch({ sort });
  };

  // `list`: what the sheet counted for this draft (applied without a second request).
  const onApplySheet = useCallback((draft, list) => {
    setFiltersOpen(false);
    const prev = filtersRef.current;
    // The sheet never edits the search: keep the one applied now (the search bar's debounce may
    // have applied it after the sheet opened). A list counted for other text is not used.
    const same = draft.q === prev.q;
    const next = same ? draft : { ...draft, q: prev.q };
    if (listParams(next).toString() === listParams(prev).toString()) return;
    if (selectedRef.current) onSelect(null);
    pendingFit.current = { mode: next.area !== prev.area ? 'always' : 'ifNoneVisible', filters: next };
    filtersRef.current = next;
    applyFilters(next, same ? list : null);
  }, [applyFilters, onSelect]);

  const onHome = useCallback(() => {
    Keyboard.dismiss();
    if (selectedRef.current) onSelect(null);
    setSnap('peek');
    setHomeReq((n) => n + 1); // centred once the map has the peek insets (see below)
  }, [onSelect]);
  // After the map's own effects in the same commit, so the page already has the new insets.
  useEffect(() => { if (homeReq) map.current?.setView(...HOME); }, [homeReq]);

  const locate = useCallback(async () => {
    if (locatingRef.current) return;
    locatingRef.current = true;
    setLocating(true);
    try {
      const p = await Location.requestForegroundPermissionsAsync();
      if (p.status !== 'granted') {
        Alert.alert('', t('locate_denied'), [
          { text: t('cancel'), style: 'cancel' },
          { text: t('open_settings'), onPress: () => Linking.openSettings() },
        ]);
        return;
      }
      const pos = await Location.getCurrentPositionAsync({ accuracy: Location.Accuracy.Balanced });
      const { latitude: lat, longitude: lng, accuracy } = pos.coords;
      setFix({ lat, lng, acc: accuracy });
      map.current?.setView(lat, lng, 16);
    } catch {
      Alert.alert(t('locate_failed'));
    } finally {
      locatingRef.current = false;
      setLocating(false);
    }
  }, [t]);

  // Refresh after a failed load: the list (and its counts), and the map page if that failed too.
  const failedRef = useRef({ error, mapFailed });
  failedRef.current = { error, mapFailed };
  const refreshAll = useCallback(() => {
    if (failedRef.current.mapFailed) map.current?.reload();
    onRetry();
  }, [onRetry]);
  // The header's refresh button: what a pull does (the list and its counts), at any snap, and the
  // map page too if it failed.
  const refreshList = useCallback(() => {
    if (failedRef.current.mapFailed) map.current?.reload();
    onRefresh();
  }, [onRefresh]);
  // The connection is back, or the person is back in the app (e.g. after signing in to a Wi-Fi's
  // page, which the network state doesn't show on iOS): refresh by itself whatever failed.
  const wasOnline = useRef(online);
  useEffect(() => {
    const back = online && !wasOnline.current;
    wasOnline.current = online;
    if (back && (failedRef.current.error || failedRef.current.mapFailed)) refreshAll();
  }, [online, refreshAll]);
  useEffect(() => {
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active' && (failedRef.current.error || failedRef.current.mapFailed)) refreshAll();
    });
    return () => sub.remove();
  }, [refreshAll]);

  const onSheetEscape = useCallback(() => {
    if (selectedRef.current) onSelect(null);
    else setSnap('peek');
  }, [onSelect]);

  // An issue opened from elsewhere (e.g. right after reporting it): show it at least half open.
  // The map page re-reveals the pin when the sheet grows.
  useEffect(() => {
    if (selected && snapRef.current === 'peek') setSnap(srRef.current ? 'full' : 'half');
  }, [selected?.rev]); // eslint-disable-line react-hooks/exhaustive-deps

  // Screen reader focus: to the issue's title when it was opened from the list; when it closes, back
  // to its row, or to the count when that row is no longer listed. Looked up when the timer fires:
  // by then the list is readable again.
  const selId = selected?.id ?? null;
  const prevSel = useRef(null);
  useEffect(() => {
    const was = prevSel.current;
    prevSel.current = selId;
    const toDetail = focusDetail.current;
    focusDetail.current = false;
    if (!srRef.current) return undefined;
    if (selId != null ? !toDetail : was == null) return undefined;
    const timer = setTimeout(() => {
      const el = selId != null ? headTitleRef.current : (rowRefs.current.get(was) || countRef.current);
      if (el) AccessibilityInfo.sendAccessibilityEvent(el, 'focus');
    }, 300);
    return () => clearTimeout(timer);
  }, [selId]);

  // A list for new filters arrived: fit the map to it when asked to.
  useEffect(() => {
    const p = pendingFit.current;
    if (!p || issuesFor !== p.filters) return;
    pendingFit.current = null;
    if (!issues?.length) return;
    if (p.mode === 'always' || (bbox && !issues.some((i) => inBox(i, bbox)))) {
      fittedFor.current = issuesFor;
      fitAll();
    }
  }, [issues, issuesFor]); // eslint-disable-line react-hooks/exhaustive-deps

  // Say the new count once after search or filters change (never after a map move or a reload),
  // queued behind what the screen reader is saying. When the map is being fitted to the new list,
  // every issue ends up in view: say the count the user will see, not the one of the old view.
  useEffect(() => {
    if (!issues) return;
    if (lastFor.current === null) { lastFor.current = issuesFor; return; }
    if (issuesFor === lastFor.current) return;
    lastFor.current = issuesFor;
    const fitted = fittedFor.current === issuesFor;
    fittedFor.current = null;
    AccessibilityInfo.announceForAccessibilityWithOptions(countText(t, {
      issues, error, bboxKnown: !!bbox, visibleCount: fitted ? total : visible.length, total,
    }), { queue: true });
  }, [issuesFor, issues]); // eslint-disable-line react-hooks/exhaustive-deps

  // Android back: the issue, then the sheet one step down, then leave. Open modals handle it themselves.
  useEffect(() => {
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (selectedRef.current) { onSelect(null); return true; }
      if (snapRef.current === 'full') { setSnap(srRef.current ? 'peek' : 'half'); return true; }
      if (snapRef.current === 'half') { setSnap('peek'); return true; }
      return false;
    });
    return () => sub.remove();
  }, [onSelect]);

  // The chips and the avatar keep the search focused (taps there don't blur it), and on iOS a sheet
  // opening over the screen leaves the keyboard up: put it away first.
  const openFilters = useCallback(() => { Keyboard.dismiss(); setFiltersOpen(true); }, []);
  const openSort = useCallback(() => { Keyboard.dismiss(); setSortOpen(true); }, []);
  const openMenu = useCallback(() => { Keyboard.dismiss(); setMenuOpen(true); }, []);
  const back = useCallback(() => onSelect(null), [onSelect]);

  const header = selected ? (
    <IssueHead id={selected.id} status={selected.status} isDemo={selected.is_demo} onBack={back} titleRef={headTitleRef} />
  ) : (
    <IssueListHeader
      issues={issues}
      visibleCount={visible.length}
      total={total}
      bboxKnown={!!bbox}
      capped={capped}
      loading={loading}
      error={error}
      failCause={failCause}
      snap={snap}
      onShowAll={fitAll}
      onRetry={refreshAll}
      onRefresh={refreshList}
      countRef={countRef}
    />
  );

  return (
    <View style={s.root} onLayout={onRootLayout}>
      <LeafletMap
        ref={map}
        style={StyleSheet.absoluteFill}
        issues={issues}
        selected={selectedForMap}
        insets={mapInsets ?? undefined}
        user={userFix}
        onSelect={onPinSelect}
        onView={onView}
        onMapTap={onMapTap}
        onMapDrag={onMapDrag}
        onFailed={setMapFailed}
        a11yHidden={snap === 'full'}
      />

      {/* Nothing to show (the list or the map page couldn't be loaded): why, and one big Refresh
          button in the middle of the map. Only with the sheet down: higher up, the band is too
          short for it beside the buttons, and the open list says the same itself. */}
      {mapInsets && snap === 'peek' && ((issues == null && !!error) || !!mapFailed) && (
        <View style={[s.failedWrap, { top: mapInsets.top, bottom: mapInsets.bottom }]} pointerEvents="box-none">
          <LoadFailed card cause={failCause} onRefresh={refreshAll} busy={loading} />
        </View>
      )}

      {heights && (
        <FabStack
          translateY={translateY}
          heights={heights}
          H={H}
          stackH={stackH}
          onStackH={setStackH}
          hidden={snap === 'full'}
          locating={locating}
          onLocate={locate}
          onReport={onReport}
          onDrafts={onDrafts}
        />
      )}

      {heights && (
        <BottomSheet
          heights={heights}
          top0={H - heights.full}
          snap={snap}
          snaps={snaps}
          onSnap={setSnap}
          translateY={translateY}
          label={t('issue_list')}
          stateLabel={t(`sheet_${snap}`)}
          hint={t('sheet_a11y_hint')}
          screenReader={screenReader}
          reduceMotion={reduceMotion}
          onHeaderLayout={onHeaderLayout}
          onEscape={onSheetEscape}
          header={header}
        >
          {(scrollEnabled) => (
            <>
              <IssueList
                data={bbox ? visible : (issues || [])}
                ranked={ranked}
                scrollEnabled={scrollEnabled}
                refreshing={refreshing}
                onRefresh={onRefresh}
                onSelect={onRowSelect}
                issues={issues}
                total={total}
                bboxKnown={!!bbox}
                capped={capped}
                error={error}
                failCause={failCause}
                loading={loading}
                onRetry={refreshAll}
                onShowAll={fitAll}
                hidden={!!selected}
                bottomPad={insets.bottom}
                rowRefs={rowRefs}
              />
              {/* The issue covers the list, which keeps its scroll position underneath. */}
              {selected && (
                <View style={[StyleSheet.absoluteFill, { backgroundColor: C.panel }]}>
                  <IssueScreen
                    key={`${selected.id}-${selected.rev}`}
                    id={selected.id}
                    variant="sheet"
                    scrollEnabled={scrollEnabled}
                    bottomPad={insets.bottom}
                    onClose={back}
                    onChanged={onIssueChanged}
                    onAddReport={onAddReport}
                    onFixPhoto={onFixPhoto}
                    onLoaded={onIssueLoaded}
                  />
                </View>
              )}
            </>
          )}
        </BottomSheet>
      )}

      <View
        style={[s.top, { top: insets.top + 8 }]}
        pointerEvents="box-none"
        onLayout={(e) => setTopBottom(Math.round(e.nativeEvent.layout.y + e.nativeEvent.layout.height))}
      >
        <View style={s.searchWrap}>
          <SearchBar value={filters.q} onSearch={onSearch} onSubmit={onSubmitSearch} onMenu={openMenu} onHome={onHome} />
        </View>
        <QuickChips
          filters={filters}
          meta={meta}
          onOpenFilters={openFilters}
          onOpenSort={openSort}
          onToggleOpen={onToggleOpen}
          onToggleTag={onToggleTag}
        />
      </View>

      <FiltersSheet
        visible={filtersOpen}
        filters={filters}
        issuesFor={issuesFor}
        issues={issues}
        meta={meta}
        onClose={() => setFiltersOpen(false)}
        onApply={onApplySheet}
      />

      <Sheet visible={sortOpen} title={t('sort')} onClose={() => setSortOpen(false)}>
        {PRIMARY_SORTS.map((v) => (
          <SheetItem key={v} label={t(`sort_${v}`)} checked={filters.sort === v} onPress={() => onSort(v)} />
        ))}
        <Eyebrow style={s.sortMore}>{t('sort_more')}</Eyebrow>
        {EXTRA_SORTS.map((v) => (
          <SheetItem key={v} label={t(`sort_${v}`)} checked={filters.sort === v} onPress={() => onSort(v)} />
        ))}
      </Sheet>

      <AppMenu
        visible={menuOpen}
        onClose={() => setMenuOpen(false)}
        // Let the menu slide away before the account sheet opens, so the two modals don't clash on iOS.
        onAccount={() => { setMenuOpen(false); setTimeout(onAccount, 350); }}
      />
    </View>
  );
}

// "My location" and "Report", riding 12 dp above the sheet at peek and half (they follow it while
// it is dragged), fading out on the way to full.
function FabStack({ translateY, heights, H, stackH, onStackH, hidden, locating, onLocate, onReport, onDrafts }) {
  const s = useStyles(makeStyles);
  const drafts = useDrafts();
  const { fabY, opacity } = useMemo(() => {
    const yHalf = heights.full - heights.half, yPeek = heights.full - heights.peek;
    const clampedY = translateY.interpolate({ inputRange: [yHalf, yPeek], outputRange: [yHalf, yPeek], extrapolate: 'clamp' });
    return {
      fabY: Animated.add(clampedY, (H - heights.full) - 12 - stackH),
      opacity: translateY.interpolate({ inputRange: [yHalf * 0.5, yHalf], outputRange: [0, 1], extrapolate: 'clamp' }),
    };
  }, [translateY, heights, H, stackH]);
  return (
    <Animated.View
      style={[s.fabs, { opacity, transform: [{ translateY: fabY }] }]}
      pointerEvents={hidden ? 'none' : 'box-none'}
      accessibilityElementsHidden={hidden}
      importantForAccessibility={hidden ? 'no-hide-descendants' : 'auto'}
      onLayout={(e) => onStackH(Math.round(e.nativeEvent.layout.height))}
    >
      <LocateButton locating={locating} onPress={onLocate} />
      {drafts.length > 0 && <DraftsFab n={drafts.length} onPress={onDrafts} />}
      <ReportFab onPress={onReport} />
    </Animated.View>
  );
}

function LocateButton({ locating, onPress }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <Pressable
      onPress={onPress}
      style={({ pressed }) => [s.locate, pressed && { backgroundColor: C.fill }]}
      accessibilityRole="button"
      accessibilityLabel={t('my_location')}
      accessibilityState={{ busy: locating }}
    >
      {locating ? <ActivityIndicator size="small" color={C.accent} /> : <Reticle />}
    </Pressable>
  );
}

// A square reticle (a square with a centre dot and four ticks), never a crosshair in a circle.
function Reticle() {
  const s = useStyles(makeStyles);
  return (
    <View style={s.reticle}>
      <View style={s.reticleBox} />
      <View style={s.reticleDot} />
      <View style={[s.tickV, { top: 0 }]} />
      <View style={[s.tickV, { top: 18 }]} />
      <View style={[s.tickH, { left: 0 }]} />
      <View style={[s.tickH, { left: 18 }]} />
    </View>
  );
}

// Reports saved with "Finish later" wait here (only while there are some).
function DraftsFab({ n, onPress }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <Pressable
      onPress={onPress}
      style={({ pressed }) => [s.drafts, pressed && { opacity: 0.85 }]}
      accessibilityRole="button"
      accessibilityLabel={t('drafts_n', { n })}
    >
      <Ionicons name="time-outline" size={18} color={C.ink} />
      <Text style={s.draftsText}>{t('drafts_n', { n })}</Text>
    </Pressable>
  );
}

function ReportFab({ onPress }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <Pressable
      onPress={onPress}
      style={({ pressed }) => [s.report, pressed && { opacity: 0.85 }]}
      accessibilityRole="button"
      accessibilityLabel={t('new_report')}
    >
      <Ionicons name="camera-outline" size={20} color={C.accentInk} />
      <Text style={s.reportText}>{t('tab_report')}</Text>
    </Pressable>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.bg },
  top: { position: 'absolute', left: 0, right: 0, gap: 8 },
  searchWrap: { paddingHorizontal: 12 },
  sortMore: { marginTop: 14, marginBottom: 4 },
  failedWrap: { position: 'absolute', left: 16, right: 16, alignItems: 'center', justifyContent: 'center' },
  fabs: { position: 'absolute', right: 12, top: 0, alignItems: 'flex-end', gap: 12 },
  locate: {
    width: 44, height: 44, borderRadius: radius.md, backgroundColor: C.panel, borderWidth: 1, borderColor: C.ink,
    alignItems: 'center', justifyContent: 'center',
  },
  reticle: { width: 22, height: 22 },
  reticleBox: { position: 'absolute', left: 5, top: 5, width: 12, height: 12, borderWidth: 2, borderColor: C.ink },
  reticleDot: { position: 'absolute', left: 9, top: 9, width: 4, height: 4, backgroundColor: C.ink },
  tickV: { position: 'absolute', left: 10, width: 2, height: 4, backgroundColor: C.ink },
  tickH: { position: 'absolute', top: 10, width: 4, height: 2, backgroundColor: C.ink },
  report: {
    height: 48, paddingHorizontal: 16, flexDirection: 'row', alignItems: 'center', gap: 8,
    borderRadius: radius.md, backgroundColor: C.accent,
  },
  reportText: { fontFamily: F.bold, fontSize: 15, color: C.accentInk },
  drafts: {
    height: 40, paddingHorizontal: 14, flexDirection: 'row', alignItems: 'center', gap: 6,
    borderRadius: radius.md, backgroundColor: C.panel, borderWidth: 1, borderColor: C.ink,
  },
  draftsText: { fontFamily: F.semi, fontSize: 14, color: C.ink },
});
