import Ionicons from '@expo/vector-icons/Ionicons';
import { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator, Alert, KeyboardAvoidingView, Linking, Platform, Pressable, ScrollView, StyleSheet, Text, View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { changePassword } from '../api';
import { useApp, useStyles } from '../AppContext';
import { useAuth } from '../AuthContext';
import { errorText, Field, LegalLinks, Notice, PasswordChecklist, TextLink } from '../components/forms';
import { Button, ErrorBox, Eyebrow, Pill } from '../components/ui';
import { F, radius, type } from '../theme';
import { PASSWORD_RULES_IOS, passwordFailures } from '../validation';
import { ConfirmEmail } from './AuthScreen';

// The signed-in account: who, email status, change password, people it blocked, help and legal
// pages, sign out, and deleting the account (App Store rule: an app that creates accounts must
// delete them too). `contactEmail` comes from /api/meta: undefined while unknown, '' when the
// operator hasn't set one. `onUnblocked`: the list and map load again (blocked people show again).
export default function AccountScreen({ onClose, onDeleted, onUnblocked, contactEmail }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const { user, refresh, signOut, unblockAll } = useAuth();
  const [loadError, setLoadError] = useState(null);
  const [changing, setChanging] = useState(false);
  const [changed, setChanged] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const [deleting, setDeleting] = useState(false); // the delete-account form is open
  const [unblocking, setUnblocking] = useState(false);

  const unblock = async () => {
    setUnblocking(true);
    try {
      await unblockAll();
      onUnblocked?.();
      Alert.alert(t('unblocked_done'));
    } catch (e) {
      Alert.alert(errorText(t, e));
    } finally {
      setUnblocking(false);
    }
  };

  // Signed in, but the account hasn't loaded yet (e.g. the app started offline).
  const load = () => {
    setLoadError(null);
    refresh().catch(setLoadError);
  };
  useEffect(() => { if (!user) load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const confirmSignOut = () => {
    Alert.alert(t('sign_out_confirm'), '', [
      { text: t('cancel'), style: 'cancel' },
      {
        text: t('sign_out'),
        style: 'destructive',
        onPress: async () => {
          setLeaving(true);
          await signOut().catch(() => {});
          onClose();
        },
      },
    ]);
  };

  const head = (
    <View style={s.head}>
      <Text style={s.headTitle} accessibilityRole="header">{t('account')}</Text>
      <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel={t('close')}>
        <Ionicons name="close" size={26} color={C.ink} />
      </Pressable>
    </View>
  );

  if (!user) {
    // Signing out still works when the account can't be loaded (offline, server down or moved):
    // the phone forgets the token even if the server can't be told.
    return (
      <View style={s.root}>
        {head}
        {loadError ? (
          <>
            <ErrorBox message={t('load_error')} onRetry={load} />
            <Button title={t('sign_out')} icon="log-out-outline" variant="outline" busy={leaving} onPress={confirmSignOut} style={s.signOutAlone} />
          </>
        ) : <ActivityIndicator style={{ marginTop: 48 }} color={C.accent} />}
      </View>
    );
  }

  return (
    <KeyboardAvoidingView style={s.root} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      {head}
      <ScrollView contentContainerStyle={[s.body, { paddingBottom: insets.bottom + 36 }]} keyboardShouldPersistTaps="handled">
        <View>
          <Eyebrow>{t('username')}</Eyebrow>
          <Text style={s.name}>{user.username}</Text>
          {user.role === 'moderator' && <Pill text={t('moderator')} color={C.ink2} />}
        </View>

        <View style={s.rows}>
          <View style={s.row}>
            <Eyebrow>{t('email')}</Eyebrow>
            <View style={s.rowLine}>
              <Text style={s.value} selectable>{user.email}</Text>
              <Pill
                text={t(user.email_verified ? 'email_confirmed' : 'email_unconfirmed')}
                color={user.email_verified ? C.ink2 : C.accentText}
                dashed={!user.email_verified}
              />
            </View>
          </View>
          {!!user.created_at && (
            <View style={s.row}>
              <Eyebrow>{t('member_since')}</Eyebrow>
              <Text style={s.value}>{t.ago(user.created_at)}</Text>
            </View>
          )}
        </View>

        {!user.email_verified && (
          <View style={s.section}>
            <Text style={s.sectionTitle}>{t('confirm_email_title')}</Text>
            <ConfirmEmail user={user} />
          </View>
        )}

        <View style={s.section}>
          <Text style={s.sectionTitle}>{t('change_password')}</Text>
          {changed && <Notice>{t('password_changed')}</Notice>}
          {user.has_password === false ? (
            // made with Google: nothing to change (a password can be added with "Forgot password?")
            <Text style={s.muted}>{t('no_password_note')}</Text>
          ) : changing ? (
            <ChangePassword
              user={user}
              onCancel={() => setChanging(false)}
              onDone={() => { setChanging(false); setChanged(true); }}
            />
          ) : (
            <Button
              title={t('change_password')}
              icon="key-outline"
              variant="outline"
              onPress={() => { setChanged(false); setChanging(true); }}
              style={{ alignSelf: 'flex-start' }}
            />
          )}
        </View>

        {user.blocked_count > 0 && (
          <View style={s.section}>
            <Text style={s.sectionTitle}>{t('blocked_people')}</Text>
            <Text style={s.muted}>{t('blocked_people_body')}</Text>
            <Button
              title={t('unblock_all', { n: user.blocked_count })}
              icon="eye-outline"
              variant="outline"
              busy={unblocking}
              onPress={unblock}
              style={{ alignSelf: 'flex-start' }}
            />
          </View>
        )}

        <View style={s.section}>
          <Text style={s.sectionTitle}>{t('help_legal')}</Text>
          {/* Not set: a note for the operator while developing; a store build just leaves it out
              (the startup log and the README's App Store list ask the operator to set it). */}
          {contactEmail !== undefined && (contactEmail || __DEV__) && (
            <View style={s.stackTight}>
              <Eyebrow>{t('contact')}</Eyebrow>
              {contactEmail ? (
                <TextLink title={contactEmail} onPress={() => Linking.openURL(`mailto:${contactEmail}`).catch(() => {})} />
              ) : (
                <Text style={s.muted}>{t('contact_unset')}</Text>
              )}
            </View>
          )}
          <LegalLinks />
        </View>

        <Button title={t('sign_out')} icon="log-out-outline" variant="outline" busy={leaving} onPress={confirmSignOut} style={s.signOut} />

        <View style={[s.section, s.danger]}>
          <Text style={s.sectionTitle}>{t('delete_account')}</Text>
          {deleting ? (
            <DeleteAccount
              noPassword={user.has_password === false}
              onCancel={() => setDeleting(false)}
              onDeleted={onDeleted}
            />
          ) : (
            <>
              <Text style={s.muted}>{t('delete_account_body')}</Text>
              <Button
                title={t('delete_account')}
                icon="trash-outline"
                variant="danger"
                onPress={() => setDeleting(true)}
                style={{ alignSelf: 'flex-start' }}
              />
            </>
          )}
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

// Asks for the password, then deletes the account on the server; the phone forgets the session
// (AuthContext), and the parent shows <AccountDeleted />. `noPassword`: an account made with Google,
// which has none: the button alone confirms (unless a password was added meanwhile).
function DeleteAccount({ noPassword: noPasswordAtFirst, onCancel, onDeleted }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const { deleteAccount } = useAuth();
  const [password, setPassword] = useState('');
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pwError, setPwError] = useState(null);
  const [error, setError] = useState(null);
  const [noPassword, setNoPassword] = useState(!!noPasswordAtFirst);

  const submit = async () => {
    setTried(true);
    if (busy || (!password && !noPassword)) return;
    setBusy(true);
    setError(null);
    setPwError(null);
    try {
      await deleteAccount(noPassword ? null : password);
      onDeleted();
    } catch (e) {
      if (e.code === 'invalid_credentials') setPwError(t('err_wrong_password'));
      else if (e.code === 'password_required' && noPassword) { setNoPassword(false); setTried(false); }
      else setError(errorText(t, e)); // account_locked, rate_limited, network…
      setBusy(false);
    }
  };

  return (
    <View style={s.stack}>
      <Notice kind="error">{t('delete_account_body')}</Notice>
      {noPassword ? <Text style={s.muted}>{t('delete_google_hint')}</Text> : (
      <Field
        label={t('password')}
        hint={t('delete_account_hint')}
        error={pwError || (tried && !password ? t('required') : null)}
        value={password}
        onChangeText={(v) => { setPassword(v); setPwError(null); }}
        password
        textContentType="password"
        autoComplete="current-password"
        returnKeyType="done"
        onSubmitEditing={submit}
        maxLength={256}
      />
      )}
      {error && <Notice kind="error">{error}</Notice>}
      <Button title={t('delete_account_confirm')} icon="trash-outline" busy={busy} onPress={submit} />
      <TextLink title={t('cancel')} onPress={onCancel} disabled={busy} />
    </View>
  );
}

// Shown in the account sheet once the account is gone (the phone is already signed out).
export function AccountDeleted({ onClose }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  return (
    <View style={[s.root, s.done, { paddingTop: 48, paddingBottom: insets.bottom + 24 }]}>
      <View style={s.doneMark}><Ionicons name="checkmark" size={30} color={C.accentInk} /></View>
      <Text style={s.doneTitle} accessibilityRole="header">{t('account_deleted_title')}</Text>
      <Text style={s.doneText}>{t('account_deleted_body')}</Text>
      <View style={{ flex: 1 }} />
      <Button title={t('close')} onPress={onClose} style={{ alignSelf: 'stretch' }} />
    </View>
  );
}

function ChangePassword({ user, onCancel, onDone }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [repeat, setRepeat] = useState('');
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [currentError, setCurrentError] = useState(null);
  const [serverFailed, setServerFailed] = useState([]);
  const [error, setError] = useState(null);
  const nextRef = useRef(null);
  const repeatRef = useRef(null);

  const failed = passwordFailures(next);

  const submit = async () => {
    setTried(true);
    if (busy || !current || failed.length || repeat !== next) return;
    setBusy(true);
    setError(null);
    setCurrentError(null);
    try {
      await changePassword(current, next);
      onDone();
    } catch (e) {
      if (e.code === 'invalid_credentials') setCurrentError(t('err_wrong_current'));
      else if (e.code === 'weak_password') setServerFailed(e.data?.failed || []);
      else setError(errorText(t, e)); // auth_required signs out: the screen switches to sign-in
    } finally {
      setBusy(false);
    }
  };

  return (
    <View style={s.stack}>
      <Field
        label={t('current_password')}
        error={currentError || (tried && !current ? t('required') : null)}
        value={current}
        onChangeText={(v) => { setCurrent(v); setCurrentError(null); }}
        password
        textContentType="password"
        autoComplete="current-password"
        returnKeyType="next"
        submitBehavior="submit"
        onSubmitEditing={() => nextRef.current?.focus()}
        maxLength={256}
      />
      <Field
        ref={nextRef}
        label={t('new_password')}
        value={next}
        onChangeText={(v) => { setNext(v); setServerFailed([]); }}
        password
        textContentType="newPassword"
        autoComplete="new-password"
        passwordRules={PASSWORD_RULES_IOS}
        returnKeyType="next"
        submitBehavior="submit"
        onSubmitEditing={() => repeatRef.current?.focus()}
        maxLength={256}
      />
      <PasswordChecklist password={next} strict={tried} serverFailed={serverFailed} />
      <Field
        ref={repeatRef}
        label={t('confirm_password')}
        error={tried && repeat !== next ? t('passwords_differ') : null}
        value={repeat}
        onChangeText={setRepeat}
        password
        textContentType="newPassword"
        autoComplete="new-password"
        passwordRules={PASSWORD_RULES_IOS}
        returnKeyType="go"
        onSubmitEditing={submit}
        maxLength={256}
      />
      {error && <Notice kind="error">{error}</Notice>}
      <Button title={t('save')} icon="checkmark" busy={busy} onPress={submit} />
      <TextLink title={t('cancel')} onPress={onCancel} disabled={busy} />
    </View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.panel },
  head: {
    flexDirection: 'row', alignItems: 'center', gap: 10, paddingLeft: 20, paddingRight: 16, paddingVertical: 14,
    borderBottomWidth: 2, borderBottomColor: C.ink,
  },
  headTitle: { ...type.h2, color: C.ink, flex: 1 },
  body: { paddingTop: 22, paddingLeft: 20, paddingRight: 16, gap: 24 },
  name: { ...type.h1, color: C.ink, marginTop: 2, marginBottom: 8 },
  rows: { borderTopWidth: 2, borderTopColor: C.ink },
  row: { paddingVertical: 12, gap: 4, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule },
  rowLine: { flexDirection: 'row', alignItems: 'center', gap: 10, flexWrap: 'wrap' },
  value: { fontFamily: F.body, fontSize: 16, lineHeight: 24, color: C.ink, flexShrink: 1 },
  section: { gap: 14 },
  sectionTitle: { ...type.h3, color: C.ink, paddingBottom: 8, borderBottomWidth: 2, borderBottomColor: C.ink },
  stack: { gap: 14 },
  stackTight: { gap: 4 },
  muted: { ...type.body, color: C.ink2 },
  signOut: { alignSelf: 'flex-start', marginTop: 8 },
  signOutAlone: { alignSelf: 'center' },
  danger: { marginTop: 20 },
  done: { alignItems: 'flex-start', paddingHorizontal: 24, gap: 12 },
  doneMark: { width: 52, height: 52, backgroundColor: C.accent, alignItems: 'center', justifyContent: 'center', borderRadius: radius.md },
  doneTitle: { ...type.h1, color: C.ink, marginTop: 12 },
  doneText: { ...type.body, fontSize: 18, lineHeight: 28, color: C.ink2 },
});
