import Ionicons from '@expo/vector-icons/Ionicons';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator, Alert, Linking, Modal, Pressable, ScrollView, Share, StyleSheet, Text, useWindowDimensions, View,
} from 'react-native';
import {
  blockAuthor, deleteReport, flagIssue, flagReport, getIssue, photoUrl, shareUrl, thumbUrl, toggleLike,
} from '../api';
import { useApp, useStyles } from '../AppContext';
import { canLike, needsTerms, useAuth } from '../AuthContext';
import { errorText, useTermsGate } from '../components/forms';
import { Button, ErrorBox, Eyebrow, Photo, Pill, Sheet, SheetItem } from '../components/ui';
import { F, radius, type } from '../theme';
import AuthScreen from './AuthScreen';

// Reasons accepted by POST /api/reports/<id>/flag, with the icon shown in the sheet.
const FLAG_REASONS = [
  ['person', 'person-outline'],
  ['not_hazard', 'close-circle-outline'],
  ['inappropriate', 'eye-off-outline'],
  ['other', 'ellipsis-horizontal'],
];
// Reasons accepted by POST /api/issues/<id>/flag (reporting the whole post).
const ISSUE_FLAG_REASONS = [
  ['fake', 'alert-circle-outline'],
  ['duplicate', 'copy-outline'],
  ['wrong_place', 'location-outline'],
  ['inappropriate', 'eye-off-outline'],
  ['other', 'ellipsis-horizontal'],
];
const SHEET_CLOSE_MS = 350; // let a sheet slide away before closing the issue or liking, so two modals don't fight on iOS

// The issue's number and status. In the home screen's sheet it has a back arrow on the left (to
// the list); as a full-screen modal, a close X on the right.
export function IssueHead({ id, status, isDemo, onBack, onClose, titleRef }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  return (
    <View style={[s.head, onBack && s.headSheet]}>
      {onBack && (
        <Pressable onPress={onBack} style={s.back} accessibilityRole="button" accessibilityLabel={t('back_to_list')}>
          <Ionicons name="chevron-back" size={24} color={C.ink} />
        </Pressable>
      )}
      <Text ref={titleRef} style={s.headTitle} accessibilityRole="header">#{id}</Text>
      {!!status && <Pill text={t(status)} color={status === 'fixed' ? C.ink2 : C.accentText} />}
      {!!isDemo && <Pill text={t('demo')} color={C.muted} dashed />}
      <View style={{ flex: 1 }} />
      {onClose && (
        <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel={t('close')}>
          <Ionicons name="close" size={26} color={C.ink} />
        </Pressable>
      )}
    </View>
  );
}

// variant 'modal': full screen with its own header, photos first. 'sheet': inside the home screen's
// list sheet (which shows IssueHead), the key facts and actions first so they fit the half sheet;
// `scrollEnabled` follows the sheet (it scrolls only when fully open).
// onFixPhoto(issue): "Show it's fixed" (App.js checks the account, then opens the fix photo screen).
export default function IssueScreen({
  id, onClose, onChanged, onAddReport, onFixPhoto, variant = 'modal', scrollEnabled = true, onLoaded, bottomPad = 0,
}) {
  const { t, C, deviceId } = useApp();
  const { user, hasSession, refresh } = useAuth();
  const s = useStyles(makeStyles);
  const { width: winW } = useWindowDimensions();
  const [stripW, setStripW] = useState(null);         // the photo strip's width (the sheet is a little narrower than the window)
  const width = stripW || winW;
  const [issue, setIssue] = useState(null);
  const [error, setError] = useState(null);
  const [page, setPage] = useState(0);
  const [busy, setBusy] = useState(false);
  const [flagging, setFlagging] = useState(null);     // report whose photo is being flagged
  const [flagReason, setFlagReason] = useState(null); // reason in flight
  const [postFlagOpen, setPostFlagOpen] = useState(false);     // the "Report post" sheet
  const [postFlagReason, setPostFlagReason] = useState(null); // reason in flight
  const [removing, setRemoving] = useState(null);     // id of the own report being deleted
  const [blocking, setBlocking] = useState(null);     // id of the report whose sender is being blocked
  const [signIn, setSignIn] = useState(null);         // sign-in sheet opened by Like ('like') or Block ('block')
  const terms = useTermsGate();                       // older accounts agree to the terms before liking
  const wantLiked = useRef(null);                     // liked state to send once the account can like
  const likeTimer = useRef(null);
  const strip = useRef(null);                         // the photo strip, back to the first photo after a delete
  const seq = useRef(0);
  // False once this issue is closed: an answer that arrives later (a like, a block, a 404) still
  // refreshes the list, but never closes the issue open by then.
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; clearTimeout(likeTimer.current); };
  }, []);
  const close = () => { if (alive.current) onClose(); };
  const uid = user?.id ?? null;

  // A reload may replace the issue only if nothing newer started meanwhile. The answer to a like
  // always does, and drops the reloads still in flight (the one that follows signing in can reach
  // the server before the like and would bring back the old "liked").
  const take = () => {
    const my = ++seq.current;
    return (data) => {
      if (my === seq.current) setIssue(data);
      return data;
    };
  };
  const put = (data) => {
    seq.current += 1;
    setIssue(data);
  };

  // The issue is no longer public (its photos were hidden, or it was deleted) since the list
  // was loaded: say so, refresh the list and map, and close.
  const gone = () => {
    onChanged?.();
    if (!alive.current) return;
    Alert.alert(t('issue_gone'));
    onClose();
  };

  // Also reloads when the account changes: "liked" is the signed-in account's.
  const load = useCallback(() => {
    if (!deviceId) return;
    setError(null);
    getIssue(id, deviceId).then(take()).catch((e) => (e.status === 404 ? gone() : setError(e)));
  }, [id, deviceId, uid]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(load, [load]);
  // The home screen keeps the pin and the sheet header in step with what was loaded.
  useEffect(() => { if (issue) onLoaded?.(issue); }, [issue]); // eslint-disable-line react-hooks/exhaustive-deps

  // After a flag, block or delete: re-fetch, or close if the whole issue is gone meanwhile (404).
  const reloadOrClose = () => {
    getIssue(id, deviceId).then(take()).catch((e) => {
      if (e.status === 404) { onChanged?.(); close(); }
    });
  };

  // Flagging a photo only sends it to the moderators' queue: nothing is hidden by flags, and how
  // many people flagged it stays private (the answer is just { flagged: true }). The reload shows
  // "You reported this".
  const flag = async (reason) => {
    const report = flagging;
    if (!report || flagReason) return;
    setFlagReason(reason);
    try {
      await flagReport(report.id, deviceId, reason);
      setFlagging(null);
      Alert.alert(t('flag_thanks'));
      reloadOrClose();
    } catch (e) {
      setFlagging(null);
      if (e.code === 'not_found') { // a moderator hid it, or its sender deleted it, meanwhile
        Alert.alert(t('flag_gone'));
        onChanged?.();
        reloadOrClose();
      } else {
        const key = `err_${e.code}`;
        Alert.alert(t(key) !== key ? t(key) : t('err_generic', { msg: e.message }));
      }
    } finally {
      setFlagReason(null);
    }
  };

  // Reporting the whole post works the same way: no account (this phone's id), nothing is hidden by
  // it, the count stays private. The reload shows "You reported this".
  const flagPost = async (reason) => {
    if (postFlagReason) return;
    setPostFlagReason(reason);
    try {
      await flagIssue(id, deviceId, reason);
      setPostFlagOpen(false);
      Alert.alert(t('post_flag_thanks'));
      reloadOrClose();
    } catch (e) {
      setPostFlagOpen(false);
      if (e.code === 'not_found') gone(); // hidden or deleted meanwhile
      else {
        const key = `err_${e.code}`;
        Alert.alert(t(key) !== key ? t(key) : t('err_generic', { msg: e.message }));
      }
    } finally {
      setPostFlagReason(null);
    }
  };

  // ---- delete one of my own reports ("mine": the signed-in account wrote it), after a confirmation.
  // The issue's only report takes the issue along: say so first.
  const confirmRemove = (report) => {
    if (removing) return;
    const body = issue.reports.length === 1 ? `${t('delete_report_body')} ${t('delete_report_last')}` : t('delete_report_body');
    Alert.alert(t('delete_report_confirm'), body, [
      { text: t('cancel'), style: 'cancel' },
      { text: t('delete'), style: 'destructive', onPress: () => remove(report) },
    ]);
  };

  // ---- block the sender of someone else's report: this account then sees nothing they sent (the
  // server leaves it out of the list, the map and the issues), and the photo goes to the moderators.
  // Undone under Account. Needs an account (any, even one whose email isn't confirmed yet).
  const confirmBlock = async (report) => {
    if (blocking) return;
    let u = user;
    if (!u && hasSession) {
      try { u = await refresh(); } catch (e) { Alert.alert(errorText(t, e)); return; }
    }
    if (!u) {
      Alert.alert(t('block_sign_in'), '', [
        { text: t('cancel'), style: 'cancel' },
        { text: t('sign_in'), onPress: () => setSignIn('block') },
      ]);
      return;
    }
    Alert.alert(t('block_title'), t('block_body'), [
      { text: t('cancel'), style: 'cancel' },
      { text: t('block_ok'), style: 'destructive', onPress: () => block(report) },
    ]);
  };

  const block = async (report) => {
    setBlocking(report.id);
    try {
      const res = await blockAuthor(report.id, deviceId);
      refresh().catch(() => {}); // blocked_count, for "Show blocked people again" under Account
      onChanged?.();             // their issues leave this account's list and map
      Alert.alert(t('blocked_done'));
      if (res.issue_hidden) { close(); return; } // nothing of this issue is left for the account
      strip.current?.scrollTo({ x: 0, animated: false });
      setPage(0);
      reloadOrClose();
    } catch (e) {
      if (e.code === 'not_found') { // hidden or deleted meanwhile
        onChanged?.();
        reloadOrClose();
      } else if (e.code === 'auth_required') {
        setSignIn('block'); // signed out elsewhere: api.js forgot the session
      } else {
        Alert.alert(errorText(t, e)); // own_report, rate_limited, network…
      }
    } finally {
      setBlocking(null);
    }
  };

  const remove = async (report) => {
    setRemoving(report.id);
    try {
      const res = await deleteReport(report.id);
      onChanged?.(); // counts, cover photo and the map change
      if (res.issue_deleted) {
        // That was the last visible report: the issue is gone from the map and list.
        Alert.alert(t('report_deleted_issue_gone'));
        close();
        return;
      }
      Alert.alert(t('report_deleted'));
      strip.current?.scrollTo({ x: 0, animated: false });
      setPage(0);
      reloadOrClose();
    } catch (e) {
      if (e.code === 'not_found') { // already gone (hidden by moderation or deleted elsewhere)
        onChanged?.();
        reloadOrClose();
      } else {
        Alert.alert(errorText(t, e)); // not_owner, auth_required, rate_limited, network…
        if (e.code === 'auth_required' || e.code === 'not_owner') load(); // "mine" is out of date
      }
    } finally {
      setRemoving(null);
    }
  };

  // ---- like: needs a signed-in account with a confirmed email. Anything short of that opens the
  // sign-in sheet on top of the issue, and the like is sent as soon as the account can like.
  const askToSignIn = (want) => {
    wantLiked.current = want;
    setSignIn('like');
  };
  const closeSignIn = () => {
    wantLiked.current = null;
    setSignIn(null);
  };

  // `want` is set after signing in: the account may already have liked this issue (e.g. on the
  // website), so it is re-read first and toggled only when it isn't in the wanted state yet.
  const sendLike = async (want = null) => {
    setBusy(true);
    try {
      if (want != null) {
        const cur = await getIssue(id, deviceId);
        if (!!cur.liked === want) { put(cur); return; }
      }
      put(await toggleLike(id, deviceId));
      onChanged?.();
    } catch (e) {
      await likeFailed(e, want ?? !issue.liked);
    } finally {
      setBusy(false);
    }
  };

  const likeFailed = async (e, want) => {
    if (e.status === 404) gone();
    else if (e.code === 'auth_required') askToSignIn(want); // expired or signed out elsewhere: api.js forgot the session
    else if (e.code === 'email_not_verified') {
      // Re-read the account so the sheet shows the confirm-your-email panel (with "send again").
      const u = await refresh().catch(() => user);
      if (canLike(u)) Alert.alert(t('err_email_not_verified')); // couldn't re-read it: don't reopen in a loop
      else askToSignIn(want);
    } else if (e.code === 'account_banned') {
      refresh().catch(() => {});
      Alert.alert(t('err_account_banned'));
    } else if (e.code === 'terms_required') {
      // The account hasn't agreed to the terms yet (the phone didn't know): agree, then like.
      refresh().catch(() => {});
      if (await terms.ask()) setTimeout(() => sendLike(want), SHEET_CLOSE_MS);
    } else {
      Alert.alert(errorText(t, e)); // network, rate_limited, …
    }
  };

  const like = async () => {
    if (busy) return;
    const want = !issue.liked;
    let u = user;
    if (!u && hasSession) {
      // Signed in, but the account hasn't loaded yet (e.g. the app started offline).
      setBusy(true);
      try { u = await refresh(); } catch (e) { Alert.alert(errorText(t, e)); return; } finally { setBusy(false); }
    }
    if (u?.banned) Alert.alert(t('err_account_banned'));
    else if (!canLike(u)) askToSignIn(want);
    else if (needsTerms(u)) { if (await terms.ask()) setTimeout(() => sendLike(want), SHEET_CLOSE_MS); }
    else sendLike();
  };

  // Signed in (and confirmed, for a like) from the sheet: close it, then send the like. Blocking
  // needs only an account: the sheet closes as soon as one is signed in, and Block is pressed again.
  useEffect(() => {
    if (!signIn || !user) return;
    if (signIn === 'like' && !canLike(user) && !user.banned) return; // still confirming the email
    const want = signIn === 'like' ? wantLiked.current : null;
    const { banned } = user;
    closeSignIn();
    likeTimer.current = setTimeout(() => {
      if (want == null) return;
      if (banned) Alert.alert(t('err_account_banned'));
      else sendLike(want);
    }, SHEET_CLOSE_MS);
  }, [signIn, user]); // eslint-disable-line react-hooks/exhaustive-deps

  const sheet = variant === 'sheet';
  const head = sheet ? null : <IssueHead id={id} status={issue?.status} isDemo={issue?.is_demo} onClose={onClose} />;

  if (!issue) {
    return (
      <View style={s.root}>
        {head}
        {error ? <ErrorBox message={t('load_error')} onRetry={load} /> : <ActivityIndicator style={{ marginTop: 48 }} color={C.accent} />}
      </View>
    );
  }

  const photoH = Math.round(width * 0.75);
  const directions = `https://www.google.com/maps/dir/?api=1&destination=${issue.lat},${issue.lng}`;
  const open = issue.status === 'open';

  const titleBlock = (
    <View>
      <Text style={s.title}>{issue.tags.length ? issue.tags.map(t.tag).join(' · ') : t.tag('other')}</Text>
      <Text style={s.meta}>{t.area(issue)} · {t('first_reported')} {t.ago(issue.created_at)}</Text>
      {/* A fix photo is waiting for a moderator: the issue stays open until it is approved. */}
      {open && !!issue.fix_pending && (
        <View style={s.badgeRow}><Pill text={t('fix_pending_badge')} color={C.ink2} dashed /></View>
      )}
    </View>
  );

  const figures = (
    <View style={s.figures}>
      <Figure value={issue.score} label={t('score')} accent first />
      <Figure value={issue.report_count} label={t('reports')} />
      <Figure value={issue.like_count} label={t('likes')} />
    </View>
  );

  const actions = (
    <View style={s.actions}>
      <Button
        style={{ flex: 1 }}
        title={t(issue.liked ? 'liked' : 'like')}
        icon={issue.liked ? 'thumbs-up' : 'thumbs-up-outline'}
        variant={issue.liked ? 'on' : 'outline'}
        disabled={busy}
        onPress={like}
      />
      <Button style={{ flex: 1 }} title={t('directions')} icon="navigate-outline" variant="outline" onPress={() => Linking.openURL(directions)} />
      <Button style={{ flex: 1 }} title={t('share')} icon="share-outline" variant="outline" onPress={() => Share.share({ message: shareUrl(issue.id) })} />
    </View>
  );

  const photos = (
    <View style={{ backgroundColor: C.photoBg }} onLayout={(e) => setStripW(Math.round(e.nativeEvent.layout.width))}>
      <ScrollView
        ref={strip}
        horizontal
        pagingEnabled
        showsHorizontalScrollIndicator={false}
        onMomentumScrollEnd={(e) => setPage(Math.round(e.nativeEvent.contentOffset.x / width))}
      >
        {/* Full photos only for the page shown and its neighbours (an issue can have a dozen
            photos of ~0.5 MB each); the others show their thumbnail until they come near. */}
        {issue.reports.map((r, i) => (
          <Photo
            key={r.id}
            uri={Math.abs(i - page) <= 1 ? photoUrl(r.photo_url) : thumbUrl(r)}
            placeholder={r.thumb_url ? { uri: photoUrl(r.thumb_url) } : undefined}
            placeholderContentFit="cover"
            style={{ width, height: photoH }}
          />
        ))}
      </ScrollView>
      {issue.reports.length > 1 && (
        <View style={s.pagerBox}>
          <Text style={s.pager}>{Math.min(page, issue.reports.length - 1) + 1} / {issue.reports.length}</Text>
        </View>
      )}
    </View>
  );

  const addBtn = <Button title={t('add_my_report')} icon="camera-outline" onPress={() => onAddReport(issue)} />;

  // "It's fixed" needs a photo taken at the place, which a moderator checks first. Fixed: the photo
  // a moderator approved, when there is one. Open: what this account sent, or someone's photo being
  // checked, or the way to send one.
  let fixArea;
  if (!open) {
    const after = issue.after_photo;
    fixArea = after ? (
      <View style={s.after}>
        <View style={s.afterHead}>
          <Eyebrow>{t('after_photo')}</Eyebrow>
          <Text style={s.afterDate}>{t.ago(after.created_at)}</Text>
        </View>
        <Photo
          uri={photoUrl(after.photo_url)}
          placeholder={{ uri: thumbUrl(after) }}
          placeholderContentFit="cover"
          style={s.afterPhoto}
        />
        <Text style={s.meta}>{t('fixed_note')}</Text>
      </View>
    ) : <Text style={s.meta}>{t('fixed_note')}</Text>;
  } else {
    let body;
    if (issue.my_fix === 'pending') {
      body = (
        <>
          <Text style={s.fixStrong}>{t('fix_mine_pending')}</Text>
          <Text style={s.meta}>{t('fix_pending_help')}</Text>
        </>
      );
    } else if (issue.fix_pending) {
      body = <Text style={s.text}>{t('fix_pending_body')}</Text>;
    } else {
      body = (
        <>
          {issue.my_fix === 'rejected' && <Text style={[s.meta, s.metaTight]}>{t('fix_mine_rejected')}</Text>}
          <Text style={s.text}>{t('fix_prompt')}</Text>
          <Button
            style={{ alignSelf: 'flex-start' }}
            title={t('fix_button')}
            icon="camera-outline"
            variant="outline"
            onPress={() => onFixPhoto?.(issue)}
          />
        </>
      );
    }
    fixArea = <View style={s.fixBox}>{body}</View>;
  }

  const reportsBlock = (
    <View>
      <Text style={s.section}>{t('reports_title')} <Text style={{ color: C.muted }}>{issue.reports.length}</Text></Text>
      {issue.reports.slice().reverse().map((r) => (
        <View key={r.id} style={s.report}>
          <View style={{ flex: 1 }}>
            {r.mine && <View style={s.mine}><Pill text={t('your_report')} color={C.accentText} /></View>}
            <Text style={r.description ? s.text : s.textNone}>{r.description || t('no_description')}</Text>
            <Text style={s.meta}>{t.ago(r.created_at)}{r.accuracy ? ` · ±${Math.round(r.accuracy)} m` : ''}</Text>
            {r.mine ? (
              // One's own photo isn't flagged but deleted.
              <Pressable
                onPress={() => confirmRemove(r)}
                disabled={!!removing}
                hitSlop={10}
                style={({ pressed }) => [s.flag, (pressed || (!!removing && removing !== r.id)) && { opacity: 0.55 }]}
                accessibilityRole="button"
                accessibilityState={{ busy: removing === r.id, disabled: !!removing }}
              >
                {removing === r.id
                  ? <ActivityIndicator size="small" color={C.danger} />
                  : <Ionicons name="trash-outline" size={13} color={C.danger} />}
                <Text style={[s.flagText, { color: C.danger }]}>{t('delete')}</Text>
              </Pressable>
            ) : (
              // Someone else's: report the photo (once per phone), and block its sender.
              <View style={s.flagRow}>
                {r.flagged_by_me ? (
                  <View style={s.flag}>
                    <Ionicons name="flag" size={13} color={C.muted} />
                    <Text style={s.flagText}>{t('flagged_already')}</Text>
                  </View>
                ) : (
                  <Pressable
                    onPress={() => setFlagging(r)}
                    hitSlop={10}
                    style={({ pressed }) => [s.flag, pressed && { opacity: 0.55 }]}
                    accessibilityRole="button"
                  >
                    <Ionicons name="flag-outline" size={13} color={C.muted} />
                    <Text style={s.flagText}>{t('flag_photo')}</Text>
                  </Pressable>
                )}
                <Pressable
                  onPress={() => confirmBlock(r)}
                  disabled={!!blocking}
                  hitSlop={10}
                  style={({ pressed }) => [s.flag, (pressed || (!!blocking && blocking !== r.id)) && { opacity: 0.55 }]}
                  accessibilityRole="button"
                  accessibilityState={{ busy: blocking === r.id, disabled: !!blocking }}
                >
                  {blocking === r.id
                    ? <ActivityIndicator size="small" color={C.muted} />
                    : <Ionicons name="ban-outline" size={13} color={C.muted} />}
                  <Text style={s.flagText}>{t('block_person')}</Text>
                </Pressable>
              </View>
            )}
          </View>
          <Photo uri={thumbUrl(r)} style={s.reportImg} />
        </View>
      ))}
    </View>
  );

  // Report the whole post (once per phone), quietly, under the reports.
  const postFlag = issue.flagged_by_me ? (
    <View style={s.flag}>
      <Ionicons name="flag" size={13} color={C.muted} />
      <Text style={s.flagText}>{t('post_flagged_already')}</Text>
    </View>
  ) : (
    <Pressable
      onPress={() => setPostFlagOpen(true)}
      hitSlop={10}
      style={({ pressed }) => [s.flag, pressed && { opacity: 0.55 }]}
      accessibilityRole="button"
    >
      <Ionicons name="flag-outline" size={13} color={C.muted} />
      <Text style={s.flagText}>{t('post_flag')}</Text>
    </Pressable>
  );

  return (
    <View style={s.root}>
      {head}
      {sheet ? (
        // In the sheet: the summary (facts and actions) first, so the half-open sheet is useful.
        <ScrollView scrollEnabled={scrollEnabled} contentContainerStyle={{ paddingBottom: 48 + bottomPad }}>
          <View style={[s.body, s.summary]}>
            {titleBlock}
            {figures}
            {actions}
          </View>
          {photos}
          <View style={s.body}>
            {addBtn}
            {fixArea}
            {reportsBlock}
            {postFlag}
          </View>
        </ScrollView>
      ) : (
        <ScrollView contentContainerStyle={{ paddingBottom: 48 + bottomPad }}>
          {photos}
          <View style={s.body}>
            {titleBlock}
            {figures}
            {addBtn}
            {actions}
            {fixArea}
            {reportsBlock}
            {postFlag}
          </View>
        </ScrollView>
      )}

      <Sheet visible={!!flagging} title={t('flag_title')} onClose={() => { if (!flagReason) setFlagging(null); }}>
        {FLAG_REASONS.map(([reason, icon]) => (
          <SheetItem
            key={reason}
            icon={icon}
            label={t(`flag_${reason}`)}
            busy={flagReason === reason}
            disabled={!!flagReason && flagReason !== reason}
            onPress={() => flag(reason)}
          />
        ))}
        <Button title={t('cancel')} variant="outline" disabled={!!flagReason} onPress={() => setFlagging(null)} style={{ marginTop: 16 }} />
      </Sheet>

      <Sheet visible={postFlagOpen} title={t('post_flag_title')} onClose={() => { if (!postFlagReason) setPostFlagOpen(false); }}>
        {ISSUE_FLAG_REASONS.map(([reason, icon]) => (
          <SheetItem
            key={reason}
            icon={icon}
            label={t(`post_flag_${reason}`)}
            busy={postFlagReason === reason}
            disabled={!!postFlagReason && postFlagReason !== reason}
            onPress={() => flagPost(reason)}
          />
        ))}
        <Button
          title={t('cancel')}
          variant="outline"
          disabled={!!postFlagReason}
          onPress={() => setPostFlagOpen(false)}
          style={{ marginTop: 16 }}
        />
      </Sheet>

      {/* Liking and blocking need an account: sign in (for a like, confirm the email too) on top of the issue. */}
      <Modal visible={!!signIn} animationType="slide" presentationStyle="pageSheet" onRequestClose={closeSignIn}>
        {!!signIn && <AuthScreen intent={signIn} onClose={closeSignIn} />}
      </Modal>
      {terms.sheet}
    </View>
  );
}

function Figure({ value, label, accent, first }) {
  const s = useStyles(makeStyles);
  return (
    <View style={[s.figure, first && s.figureFirst]}>
      <Text style={[s.figureValue, accent && s.figureAccent]}>{value}</Text>
      <Eyebrow>{label}</Eyebrow>
    </View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.panel },
  head: {
    flexDirection: 'row', alignItems: 'center', gap: 10, paddingLeft: 18, paddingRight: 16, paddingVertical: 12,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  // In the list sheet: the sheet draws the rule under it, and the back arrow takes the left margin.
  headSheet: { paddingLeft: 6, paddingTop: 0, paddingBottom: 8, borderBottomWidth: 0, gap: 8 },
  back: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center', marginRight: -4 },
  headTitle: { ...type.h3, color: C.ink },
  // On the photo: white on a dark box, whatever the theme.
  pagerBox: {
    position: 'absolute', right: 8, bottom: 8, borderRadius: radius.sm, overflow: 'hidden', backgroundColor: 'rgba(0,0,0,.6)',
  },
  pager: { color: '#fff', paddingHorizontal: 10, paddingVertical: 4, fontFamily: F.semi, fontSize: 12 },
  body: { paddingTop: 22, paddingLeft: 22, paddingRight: 18, gap: 20 },
  summary: { paddingTop: 16, paddingBottom: 22 },
  title: { ...type.h1, color: C.ink },
  meta: { ...type.small, color: C.muted, marginTop: 4 },
  metaTight: { marginTop: 0 },
  badgeRow: { flexDirection: 'row', marginTop: 8 },
  figures: { flexDirection: 'row', borderTopWidth: 2, borderTopColor: C.ink, borderBottomWidth: 1, borderBottomColor: C.rule },
  figure: { flex: 1, paddingVertical: 10, paddingLeft: 12, borderLeftWidth: 1, borderLeftColor: C.rule },
  figureFirst: { flex: 1.3, paddingLeft: 0, borderLeftWidth: 0 },
  figureValue: { fontFamily: F.semi, fontSize: 34, lineHeight: 38, letterSpacing: -0.5, color: C.ink },
  figureAccent: { color: C.accentText },
  actions: { flexDirection: 'row', gap: 8 },
  fixBox: { borderLeftWidth: 3, borderLeftColor: C.ink, paddingLeft: 14, gap: 8 },
  fixStrong: { fontFamily: F.semi, fontSize: 16, lineHeight: 24, color: C.ink },
  after: { gap: 8 },
  afterHead: { flexDirection: 'row', alignItems: 'baseline', gap: 8 },
  afterDate: { ...type.small, color: C.muted },
  afterPhoto: { width: '100%', aspectRatio: 4 / 3, borderRadius: radius.md, backgroundColor: C.photoBg },
  section: { ...type.h3, color: C.ink, paddingBottom: 8, borderBottomWidth: 2, borderBottomColor: C.ink },
  report: { flexDirection: 'row', gap: 14, paddingVertical: 12, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule },
  reportImg: { width: 56, height: 56, borderRadius: radius.sm, backgroundColor: C.fill },
  flag: { flexDirection: 'row', alignItems: 'center', gap: 5, alignSelf: 'flex-start', marginTop: 6 },
  flagRow: { flexDirection: 'row', flexWrap: 'wrap', columnGap: 18 },
  mine: { marginBottom: 6 },
  flagText: { fontFamily: F.medium, fontSize: 12.5, lineHeight: 18, color: C.muted },
  text: { ...type.body, color: C.ink },
  textNone: { ...type.body, color: C.muted, fontStyle: 'italic' },
});
