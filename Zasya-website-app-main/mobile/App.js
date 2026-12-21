// One import per weight: the package's index file would pull all nine weights of Onest into the
// app download, five of them never used.
import { Onest_400Regular } from '@expo-google-fonts/onest/400Regular';
import { Onest_500Medium } from '@expo-google-fonts/onest/500Medium';
import { Onest_600SemiBold } from '@expo-google-fonts/onest/600SemiBold';
import { Onest_700Bold } from '@expo-google-fonts/onest/700Bold';
import Ionicons from '@expo/vector-icons/Ionicons'; // likewise: only the icon set the app uses
import { useFonts } from 'expo-font';
import * as SplashScreen from 'expo-splash-screen';
import { StatusBar } from 'expo-status-bar';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Modal, StyleSheet, Text, View } from 'react-native';
import { SafeAreaProvider, useSafeAreaInsets } from 'react-native-safe-area-context';
import { getMeta, listIssues, noticesSeen, restoreSession } from './src/api';
import { AppProvider, useApp, useStyles } from './src/AppContext';
import { AuthProvider, canReport, needsTerms, useAuth } from './src/AuthContext';
import { clearPreviews } from './src/components/FiltersSheet';
import { errorText, useTermsGate } from './src/components/forms';
import NoticeSheet from './src/components/Notices';
import { CONFIG_ERROR } from './src/config';
import { draftPhoto } from './src/drafts';
import { DEFAULT_FILTERS } from './src/filters';
import { makeT } from './src/i18n';
import AccountScreen, { AccountDeleted } from './src/screens/AccountScreen';
import AuthScreen from './src/screens/AuthScreen';
import DraftsScreen from './src/screens/DraftsScreen';
import FixScreen from './src/screens/FixScreen';
import MapScreen from './src/screens/MapScreen';
import ReportScreen from './src/screens/ReportScreen';
import { type } from './src/theme';

// The native splash (app.json, expo-splash-screen) stays up until the fonts and the first issue
// list (or its error) are in, so the app opens on content rather than on empty screens.
SplashScreen.preventAutoHideAsync().catch(() => {});
SplashScreen.setOptions({ duration: 250, fade: true });
const SPLASH_MAX_MS = 6000; // a slow or dead network never keeps the splash up longer than this

// The first list is requested as soon as the bundle runs (while the fonts load and before the
// map page exists), and Main's first load picks up this request instead of sending its own. The
// stored sign-in is read first (a few ms from the keystore): the list of an account that blocked
// someone leaves that person's reports out, also right after a restart.
const launch = CONFIG_ERROR ? null : Promise.all([
  restoreSession().catch(() => false).then(() => listIssues(DEFAULT_FILTERS)),
  getMeta(),
]);
launch?.catch(() => {}); // the error is handled where the result is used
let launchUnused = !!launch;

function Main() {
  const { t, theme } = useApp();
  const { user, hasSession, refresh } = useAuth();
  const s = useStyles(makeStyles);
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const [issues, setIssues] = useState(null);
  const [issuesFor, setIssuesFor] = useState(null); // the filters `issues` answers
  const [meta, setMeta] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false); // a pull to refresh (the list's spinner)
  const [selected, setSelected] = useState(null); // null | { id, lat, lng, status, is_demo, rev }: the issue open in the sheet
  const [report, setReport] = useState(null); // null | { joinIssue } | { draft } (the report screen) | { fixIssue } (a fix photo)
  const [draftsOpen, setDraftsOpen] = useState(false); // the "Finish later" drafts
  const [noticesRead, setNoticesRead] = useState([]); // notice ids read on this phone (until /me says so too)
  // null | { intent: 'account' | 'deleted' } | { intent: 'report', joinIssue } | { intent: 'fix', fixIssue }
  const [auth, setAuth] = useState(null);
  const terms = useTermsGate();               // older accounts agree to the terms before their first report
  const seq = useRef(0);
  const ctrl = useRef(null);
  const primed = useRef(null);  // { filters, list }: the Filters sheet already fetched this list
  const metaRef = useRef(null);
  const issuesRef = useRef(issues);
  issuesRef.current = issues;
  const revRef = useRef(0);

  // `pull`: pull to refresh. `withMeta`: also reload /api/meta (type counts, areas): after a pull,
  // a report or fix photo, a block or unblock, deleting the account, a retry; not for every filter change.
  // A newer load cancels the one still running.
  const load = useCallback(async ({ pull = false, withMeta } = {}) => {
    const my = ++seq.current;
    ctrl.current?.abort();
    const c = new AbortController();
    ctrl.current = c;
    setLoading(true);
    if (pull) setRefreshing(true);
    if (pull || withMeta) clearPreviews(); // the Filters sheet's counted lists are out of date too
    const p = primed.current;
    primed.current = null; // a preview list is used once
    // The launch request answers only the very first load, and only for the default filters.
    const fromLaunch = launchUnused && filters === DEFAULT_FILTERS;
    launchUnused = false;
    const needMeta = withMeta ?? !metaRef.current;
    try {
      let list, m = metaRef.current;
      if (fromLaunch) [list, m] = await launch;
      else {
        // Never on a pull or a reload after a change: blocked people and new reports must show.
        const usePrimed = p && p.filters === filters && !pull && !withMeta;
        [list, m] = await Promise.all([
          usePrimed ? p.list : listIssues(filters, { signal: c.signal }),
          needMeta ? getMeta() : m,
        ]);
      }
      if (my !== seq.current) return;
      setIssues(list);
      setIssuesFor(filters);
      if (m) { metaRef.current = m; setMeta(m); }
      setError(null);
    } catch (e) {
      if (my === seq.current && e.code !== 'aborted') setError(e);
    } finally {
      if (my === seq.current) { setLoading(false); setRefreshing(false); }
    }
  }, [filters]);

  useEffect(() => { load(); }, [load]); // typing is debounced in the search bar
  // For callbacks that may run after the filters changed (an issue's like or block answering late):
  // they reload the filters applied now, never the ones from when they were made.
  const loadRef = useRef(load);
  loadRef.current = load;

  // The list of an account that blocked someone leaves those people's reports out: load it again
  // when such an account signs in or out (not for everyone else, so a start costs no extra request).
  const uid = user?.id ?? null;
  const blocks = user?.blocked_count ?? 0;
  const seen = useRef({ uid, blocks });
  useEffect(() => {
    const prev = seen.current;
    seen.current = { uid, blocks };
    if (prev.uid === uid && prev.blocks === blocks) return;
    clearPreviews(); // counted for the account (and blocks) before
    if (prev.uid !== uid && (prev.blocks > 0 || blocks > 0)) load({ withMeta: true });
  }, [uid, blocks]); // eslint-disable-line react-hooks/exhaustive-deps

  // `list`: the list the Filters sheet counted for these filters (no second request).
  const applyFilters = useCallback((next, list) => {
    if (list) primed.current = { filters: next, list };
    setFilters(next);
  }, []);

  // Opens an issue in the sheet (null: back to the list). `target` is an id, a list row, or
  // { id, lat, lng } from the map; what the list knows fills in the rest.
  const select = useCallback((target) => {
    if (target == null) { setSelected(null); return; }
    const id = typeof target === 'number' ? target : target.id;
    const known = issuesRef.current?.find((i) => i.id === id) || (typeof target === 'object' ? target : {});
    setSelected({
      id,
      lat: known.lat ?? null,
      lng: known.lng ?? null,
      status: known.status ?? null,
      is_demo: known.is_demo ?? null,
      rev: ++revRef.current,
    });
  }, []);

  // The issue as loaded may differ from the list's copy (or there was none, e.g. a new report).
  const onIssueLoaded = useCallback((issue) => setSelected((s) => (
    s && s.id === issue.id && (s.lat !== issue.lat || s.lng !== issue.lng || s.status !== issue.status || s.is_demo !== issue.is_demo)
      ? { ...s, lat: issue.lat, lng: issue.lng, status: issue.status, is_demo: issue.is_demo }
      : s
  )), []);

  // Reporting and sending a fix photo need a signed-in account with a confirmed email; anything
  // short of that opens the sign-in sheet first, which hands over to the camera once the account
  // can. An issue open in the sheet stays open under the report or fix screen.
  // intent 'report' | 'fix'; next: { joinIssue } | { fixIssue }, what the camera screen opens with.
  const openFlow = async (intent, next) => {
    let u = user;
    if (!u && hasSession) {
      // Signed in, but the account hasn't loaded yet (e.g. the app started offline).
      try { u = await refresh(); } catch (e) { Alert.alert(errorText(t, e)); return; }
    }
    if (u?.banned) { Alert.alert(t('err_account_banned')); return; }
    if (canReport(u)) toCamera(next, u);
    else setAuth({ intent, ...next });
  };
  const openReport = (joinIssue = null) => openFlow('report', { joinIssue });
  const openFix = (issue) => openFlow('fix', { fixIssue: issue });
  // A draft: its photo is read from the phone, then it opens like a report (sign-in and terms first).
  const openDraft = async (d) => {
    let base64;
    try { base64 = await draftPhoto(d); } catch { Alert.alert(t('err_draft_save')); return; }
    setDraftsOpen(false);
    setTimeout(() => openFlow('report', { draft: { ...d, base64 } }), 400);
  };

  // Moderator notices: shown once; "Got it" tells the server, then the account is read again.
  const notices = (user?.notices || []).filter((n) => !noticesRead.includes(n.id));
  const readNotices = (ids) => {
    setNoticesRead((cur) => [...cur, ...ids]);
    noticesSeen(ids).then(() => refresh()).catch(() => {});
  };

  // The camera, once the account agreed to the terms (asked once, for accounts from before them).
  const toCamera = async (next, u) => {
    if (!needsTerms(u)) { setReport(next); return; }
    if (await terms.ask()) setTimeout(() => setReport(next), 400); // let the sheet slide away first
  };

  // Signed in (and confirmed) from the report or fix gate: continue to the camera.
  useEffect(() => {
    if ((auth?.intent !== 'report' && auth?.intent !== 'fix') || !canReport(user)) return;
    const { intent, ...next } = auth; // eslint-disable-line no-unused-vars
    setAuth(null);
    setTimeout(() => toCamera(next, user), 400); // let the sign-in sheet slide away first
  }, [auth, user]); // eslint-disable-line react-hooks/exhaustive-deps

  // A fix photo was stored (also when its screen was closed while it uploaded): the list, the pin and
  // the issue, if it is still the one open in the sheet, show that it is being checked. The issue is
  // opened again (a new `rev`), which loads it afresh under the fix screen.
  const fixSent = useCallback((issueId) => {
    loadRef.current({ withMeta: true });
    const rev = ++revRef.current;
    setSelected((cur) => (cur && cur.id === issueId ? { ...cur, rev } : cur));
  }, []);

  const openAccount = useCallback(() => setAuth({ intent: 'account' }), []);
  const reload = useCallback(() => loadRef.current({ withMeta: true }), []);
  const pull = useCallback(() => loadRef.current({ pull: true, withMeta: true }), []);

  return (
    <View style={s.root}>
      <StatusBar style={theme === 'dark' ? 'light' : 'dark'} />
      <MapScreen
        issues={issues}
        issuesFor={issuesFor}
        meta={meta}
        error={error}
        loading={loading}
        refreshing={refreshing}
        filters={filters}
        applyFilters={applyFilters}
        selected={selected}
        onSelect={select}
        onIssueLoaded={onIssueLoaded}
        onIssueChanged={reload}
        onRefresh={pull}
        onRetry={reload}
        onReport={() => openReport()}
        onAddReport={openReport}
        onFixPhoto={openFix}
        onAccount={openAccount}
        onDrafts={() => setDraftsOpen(true)}
      />

      <Modal visible={!!report} animationType="slide" presentationStyle="fullScreen" onRequestClose={() => setReport(null)}>
        {report && (report.fixIssue ? (
          <FixScreen
            issue={report.fixIssue}
            onClose={() => setReport(null)}
            onSent={fixSent}
            onSubmitted={(issueId) => {
              // Turned away (a photo already waiting, already fixed, or gone): the issue reloads
              // with what is true now; one that is gone closes.
              load({ withMeta: true });
              setReport(null);
              if (issueId) setTimeout(() => select({ id: issueId }), 400);
              else select(null);
            }}
          />
        ) : (
          <ReportScreen
            joinIssue={report.joinIssue}
            draft={report.draft}
            onClose={() => setReport(null)}
            onSubmitted={(issueId) => {
              load({ withMeta: true });
              setReport(null);
              if (issueId) setTimeout(() => select({ id: issueId }), 400);
            }}
          />
        ))}
      </Modal>

      {/* Account when signed in; otherwise sign in / create account (also the report and fix gate).
          After deleting the account the sheet says so; the phone is already signed out. */}
      <Modal visible={!!auth} animationType="slide" presentationStyle="pageSheet" onRequestClose={() => setAuth(null)}>
        {auth && (auth.intent === 'deleted'
          ? <AccountDeleted onClose={() => setAuth(null)} />
          : auth.intent === 'account' && hasSession
            ? (
              <AccountScreen
                contactEmail={meta?.contact_email}
                onClose={() => setAuth(null)}
                onDeleted={() => { setAuth({ intent: 'deleted' }); load({ withMeta: true }); }}
                onUnblocked={() => load({ withMeta: true })}
              />
            )
            : <AuthScreen intent={auth.intent} onClose={() => setAuth(null)} />)}
      </Modal>
      <Modal visible={draftsOpen} animationType="slide" presentationStyle="pageSheet" onRequestClose={() => setDraftsOpen(false)}>
        {draftsOpen && <DraftsScreen onClose={() => setDraftsOpen(false)} onFinish={openDraft} />}
      </Modal>
      {!report && !auth && !draftsOpen && <NoticeSheet notices={notices} onSeen={readNotices} />}
      {terms.sheet}
    </View>
  );
}

// A release build without a usable server address (see src/config.js): say so, in both
// languages, instead of quietly failing to load anything.
function ConfigError() {
  const { theme } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  return (
    <View style={[s.configRoot, { paddingTop: insets.top + 48, paddingBottom: insets.bottom + 24 }]}>
      <StatusBar style={theme === 'dark' ? 'light' : 'dark'} />
      <View style={s.configMark} />
      {['mn', 'en'].map((l) => {
        const t = makeT(l);
        return (
          <View key={l} style={s.configBlock}>
            <Text style={s.configTitle} accessibilityRole="header">{t('config_error_title')}</Text>
            <Text style={s.configText}>{t(`config_error_${CONFIG_ERROR}`)}</Text>
          </View>
        );
      })}
    </View>
  );
}

export default function App() {
  // The icon font loads with the text fonts, so no icon pops in after the splash is gone.
  const [fontsLoaded, fontError] = useFonts({
    ...Ionicons.font,
    Onest_400Regular, Onest_500Medium, Onest_600SemiBold, Onest_700Bold,
  });
  const [dataIn, setDataIn] = useState(!launch);
  const [timedOut, setTimedOut] = useState(false);
  const fontsReady = fontsLoaded || !!fontError; // a font that failed falls back to the system one

  useEffect(() => {
    let alive = true;
    const done = () => { if (alive) setDataIn(true); };
    launch?.then(done, done);
    const timer = setTimeout(() => { if (alive) setTimedOut(true); }, SPLASH_MAX_MS);
    return () => { alive = false; clearTimeout(timer); };
  }, []);

  const ready = (fontsReady && dataIn) || timedOut;
  useEffect(() => { if (ready) SplashScreen.hide(); }, [ready]);

  if (!fontsReady && !timedOut) return null; // still under the splash
  return (
    <SafeAreaProvider>
      <AppProvider>
        {CONFIG_ERROR ? <ConfigError /> : (
          <AuthProvider>
            <Main />
          </AuthProvider>
        )}
      </AppProvider>
    </SafeAreaProvider>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.bg },
  configRoot: { flex: 1, backgroundColor: C.panel, paddingHorizontal: 24, gap: 28 },
  configMark: { width: 10, height: 26, backgroundColor: C.accent },
  configBlock: { gap: 8, paddingTop: 14, borderTopWidth: 2, borderTopColor: C.ink },
  configTitle: { ...type.h2, color: C.ink },
  configText: { ...type.body, color: C.ink2 },
});
