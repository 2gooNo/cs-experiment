import Ionicons from '@expo/vector-icons/Ionicons';
import { useRef, useState } from 'react';
import { KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { deleteBannedAccount, register, requestPasswordReset } from '../api';
import { useApp, useStyles } from '../AppContext';
import { useAuth } from '../AuthContext';
import { useGoogleAvailable } from '../google';
import {
  errorText, Field, LegalLinks, Notice, openLegal, PasswordChecklist, TextLink, useResend,
} from '../components/forms';
import { Button } from '../components/ui';
import { F, radius, type } from '../theme';
import {
  normalizeEmail, normalizeUsername, PASSWORD_RULES_IOS, passwordFailures, validEmail, validUsername,
} from '../validation';

// Sign in / create account / forgot password, as a modal sheet.
// intent 'report' / 'fix' / 'like': opened by the Report, "Show it's fixed" or Like button. It explains
// why an account is needed and, once signed in but not yet confirmed, shows the confirm-your-email
// panel. The opener closes the sheet and carries on (App.js or the report and fix screens to the
// camera or the upload, IssueScreen sends the like) as soon as the account can.
// intent 'block': opened by "Block sender"; IssueScreen closes it as soon as an account is signed in.
// An account a moderator blocked can't sign in, but can delete itself from here (deleteBanned).
export default function AuthScreen({ intent, onClose }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const { user, signOut } = useAuth();
  const [mode, setMode] = useState('signIn'); // signIn | signUp | google | forgot | checkEmail | deleteBanned | bannedDeleted
  const [identifier, setIdentifier] = useState('');
  const [registered, setRegistered] = useState(null); // { username, email } after sign-up
  const [google, setGoogle] = useState(null); // back from Google as someone new: { signup, ticket, verifier }
  const [notice, setNotice] = useState(null); // e.g. "this sign-in with Google has expired"

  const confirming = !!user && !user.email_verified;
  const title = confirming ? t('confirm_email_title') : {
    signIn: t('sign_in'),
    signUp: t('sign_up'),
    google: t('google_title'),
    forgot: t('forgot_password'),
    checkEmail: t('check_email_title'),
    deleteBanned: t('delete_banned_account'),
    bannedDeleted: t('account_deleted_title'),
  }[mode];

  let body;
  if (mode === 'bannedDeleted') {
    body = (
      <>
        <Notice>{t('account_deleted_body')}</Notice>
        <Button title={t('close')} onPress={onClose} />
      </>
    );
  } else if (mode === 'deleteBanned') {
    body = (
      <DeleteBanned
        identifier={identifier.trim()}
        onCancel={() => setMode('signIn')}
        onDeleted={() => { setIdentifier(''); setMode('bannedDeleted'); }}
      />
    );
  } else if (confirming) {
    body = (
      <>
        <ConfirmEmail user={user} />
        <TextLink title={t('sign_out')} onPress={() => signOut().catch(() => {})} style={{ marginTop: 6 }} />
      </>
    );
  } else if (mode === 'google' && google) {
    body = (
      <GoogleSignUp
        google={google}
        onExpired={() => { setGoogle(null); setNotice(t('err_google_expired')); setMode('signIn'); }}
      />
    );
  } else if (mode === 'signUp') {
    body = (
      <SignUp
        onGoogle={(out) => { setGoogle(out); setMode('google'); }}
        onSignIn={() => setMode('signIn')}
        onDone={(acct) => { setRegistered(acct); setIdentifier(acct.username); setMode('checkEmail'); }}
      />
    );
  } else if (mode === 'forgot') {
    body = <Forgot initialEmail={identifier.includes('@') ? identifier.trim() : ''} onBack={() => setMode('signIn')} />;
  } else if (mode === 'checkEmail' && registered) {
    body = <CheckEmail email={registered.email} onSignIn={() => setMode('signIn')} />;
  } else {
    body = (
      <SignIn
        intent={intent}
        notice={notice}
        onGoogle={(out) => { setNotice(null); setGoogle(out); setMode('google'); }}
        identifier={identifier}
        setIdentifier={setIdentifier}
        onForgot={() => setMode('forgot')}
        onSignUp={() => setMode('signUp')}
        onDeleteBanned={() => setMode('deleteBanned')}
      />
    );
  }

  return (
    <KeyboardAvoidingView style={s.root} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <View style={s.head}>
        <Text style={s.headTitle} accessibilityRole="header">{title}</Text>
        <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel={t('close')}>
          <Ionicons name="close" size={26} color={C.ink} />
        </Pressable>
      </View>
      <ScrollView contentContainerStyle={[s.body, { paddingBottom: insets.bottom + 36 }]} keyboardShouldPersistTaps="handled">
        {body}
        <LegalLinks style={s.legal} />
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

// "Continue with Google", above the sign-in and sign-up forms (only where useGoogleAvailable).
// Someone new comes back with a ticket and picks a username next (onSignup); a known account is
// signed in, and the parent moves on as after any sign-in.
function GoogleButton({ onSignup }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const { googleSignIn } = useAuth();
  const available = useGoogleAvailable();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  if (!available) return null;

  const go = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const out = await googleSignIn();
      if (out?.signup) onSignup(out);
    } catch (e) {
      setError(errorText(t, e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Button title={t('google_continue')} icon="logo-google" variant="outline" busy={busy} onPress={go} />
      {error && <Notice kind="error">{error}</Notice>}
      <View style={s.orRow} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
        <View style={s.orLine} />
        <Text style={s.small}>{t('auth_or')}</Text>
        <View style={s.orLine} />
      </View>
    </>
  );
}

// Back from Google as someone new: a username (Google's name or address suggests one) and the
// terms, then the account is made with the address Google confirmed, and signed in.
function GoogleSignUp({ google, onExpired }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const { googleFinish } = useAuth();
  const [username, setUsername] = useState(google.signup.username || '');
  const [agreed, setAgreed] = useState(false);
  const [tried, setTried] = useState(false);
  const [server, setServer] = useState({}); // { username, terms, form }
  const [busy, setBusy] = useState(false);

  const errors = {
    username: server.username || (tried && !validUsername(username) ? t('err_bad_username') : null),
    terms: server.terms || (tried && !agreed ? t('err_terms_required') : null),
  };

  const submit = async () => {
    setTried(true);
    if (busy || !validUsername(username) || !agreed) return;
    setBusy(true);
    setServer({});
    try {
      await googleFinish(google, normalizeUsername(username));
      // signed in: the parent moves on
    } catch (e) {
      if (e.code === 'google_expired') onExpired();
      else if (['username_taken', 'bad_username'].includes(e.code)) setServer({ username: t(`err_${e.code}`) });
      else if (e.code === 'terms_required') setServer({ terms: t('err_terms_required') });
      else setServer({ form: errorText(t, e) });
      setBusy(false);
    }
  };

  return (
    <>
      <Text style={s.lead}>{t('google_lead', { email: google.signup.email })}</Text>
      <Field
        label={t('username')}
        hint={t('username_hint')}
        error={errors.username}
        value={username}
        onChangeText={(v) => { setUsername(v); setServer((x) => ({ ...x, username: null })); }}
        textContentType="username"
        autoComplete="username-new"
        returnKeyType="done"
        maxLength={60}
      />
      <AgreeTerms
        checked={agreed}
        onToggle={() => { setAgreed((v) => !v); setServer((x) => ({ ...x, terms: null })); }}
        error={errors.terms}
      />
      {server.form && <Notice kind="error">{server.form}</Notice>}
      <Button title={t('google_create')} icon="person-add-outline" busy={busy} onPress={submit} />
    </>
  );
}

function SignIn({ intent, notice, onGoogle, identifier, setIdentifier, onForgot, onSignUp, onDeleteBanned }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const { signIn } = useAuth();
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [banned, setBanned] = useState(false); // "blocked by a moderator": offer to delete the account
  const pwRef = useRef(null);

  const submit = async () => {
    if (busy || !identifier.trim() || !password) return;
    setBusy(true);
    setError(null);
    setBanned(false);
    try {
      await signIn(identifier.trim(), password);
      // The parent now shows the next step (confirm email, account, or the camera).
    } catch (e) {
      setError(errorText(t, e));
      setBanned(e.code === 'account_banned');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {(intent === 'report' || intent === 'fix' || intent === 'like') && (
        <View style={s.why}>
          <Text style={s.whyTitle}>
            {t(intent === 'like' ? 'sign_in_to_like' : intent === 'fix' ? 'sign_in_to_fix' : 'sign_in_to_report')}
          </Text>
          <Text style={s.small}>{t('account_why')}</Text>
        </View>
      )}
      {notice && <Notice kind="error">{notice}</Notice>}
      <GoogleButton onSignup={onGoogle} />
      <Field
        label={t('identifier')}
        value={identifier}
        onChangeText={setIdentifier}
        keyboardType="email-address"
        textContentType="username"
        autoComplete="username"
        returnKeyType="next"
        submitBehavior="submit"
        onSubmitEditing={() => pwRef.current?.focus()}
        maxLength={254}
      />
      <Field
        ref={pwRef}
        label={t('password')}
        value={password}
        onChangeText={setPassword}
        password
        textContentType="password"
        autoComplete="current-password"
        returnKeyType="go"
        onSubmitEditing={submit}
        maxLength={256}
      />
      {error && <Notice kind="error">{error}</Notice>}
      {banned && <TextLink title={t('delete_banned_account')} onPress={onDeleteBanned} />}
      <Button title={t('sign_in')} icon="log-in-outline" busy={busy} disabled={!identifier.trim() || !password} onPress={submit} />
      <TextLink title={t('forgot_password')} onPress={onForgot} />
      <View style={s.switchRow}>
        <Text style={s.switchText}>{t('no_account')}</Text>
        <Button title={t('sign_up')} variant="outline" icon="person-add-outline" onPress={onSignUp} />
      </View>
    </>
  );
}

function SignUp({ onDone, onSignIn, onGoogle }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [repeat, setRepeat] = useState('');
  const [touched, setTouched] = useState({}); // a field's problem shows once it has been left…
  const [tried, setTried] = useState(false);  // …or after the first submit
  const [server, setServer] = useState({});   // { username, email, form } messages from the server
  const [serverFailed, setServerFailed] = useState([]);
  const [agreed, setAgreed] = useState(false); // Terms of use + Privacy policy
  const [busy, setBusy] = useState(false);
  const emailRef = useRef(null);
  const pwRef = useRef(null);
  const repeatRef = useRef(null);

  const failed = passwordFailures(password);
  const show = (f) => tried || touched[f];
  const leave = (f) => () => setTouched((x) => ({ ...x, [f]: true }));
  const errors = {
    username: server.username || (show('username') && !validUsername(username) ? t('err_bad_username') : null),
    email: server.email || (show('email') && !validEmail(email) ? t('err_bad_email') : null),
    repeat: show('repeat') && repeat !== password ? t('passwords_differ') : null,
    terms: server.terms || (tried && !agreed ? t('err_terms_required') : null),
  };

  const submit = async () => {
    setTried(true);
    if (busy || !validUsername(username) || !validEmail(email) || failed.length || repeat !== password || !agreed) return;
    const acct = { username: normalizeUsername(username), email: normalizeEmail(email) };
    setBusy(true);
    setServer({});
    try {
      await register({ ...acct, password });
      onDone(acct);
    } catch (e) {
      if (['username_taken', 'bad_username'].includes(e.code)) setServer({ username: t(`err_${e.code}`) });
      else if (e.code === 'bad_email') setServer({ email: t('err_bad_email') });
      else if (e.code === 'terms_required') setServer({ terms: t('err_terms_required') });
      else if (e.code === 'weak_password') setServerFailed(e.data?.failed || []);
      else setServer({ form: errorText(t, e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Text style={s.small}>{t('anon_note')}</Text>
      <GoogleButton onSignup={onGoogle} />
      <Field
        label={t('username')}
        hint={t('username_hint')}
        error={errors.username}
        value={username}
        onChangeText={(v) => { setUsername(v); setServer((x) => ({ ...x, username: null })); }}
        onBlur={leave('username')}
        textContentType="username"
        autoComplete="username-new"
        returnKeyType="next"
        submitBehavior="submit"
        onSubmitEditing={() => emailRef.current?.focus()}
        maxLength={60}
      />
      <Field
        ref={emailRef}
        label={t('email')}
        hint={t('email_hint')}
        error={errors.email}
        value={email}
        onChangeText={(v) => { setEmail(v); setServer((x) => ({ ...x, email: null })); }}
        onBlur={leave('email')}
        keyboardType="email-address"
        textContentType="emailAddress"
        autoComplete="email"
        returnKeyType="next"
        submitBehavior="submit"
        onSubmitEditing={() => pwRef.current?.focus()}
        maxLength={254}
      />
      <Field
        ref={pwRef}
        label={t('password')}
        value={password}
        onChangeText={(v) => { setPassword(v); setServerFailed([]); }}
        password
        textContentType="newPassword"
        autoComplete="new-password"
        passwordRules={PASSWORD_RULES_IOS}
        returnKeyType="next"
        submitBehavior="submit"
        onSubmitEditing={() => repeatRef.current?.focus()}
        maxLength={256}
      />
      <PasswordChecklist password={password} strict={tried} serverFailed={serverFailed} />
      <Field
        ref={repeatRef}
        label={t('confirm_password')}
        error={errors.repeat}
        value={repeat}
        onChangeText={setRepeat}
        onBlur={leave('repeat')}
        password
        textContentType="newPassword"
        autoComplete="new-password"
        passwordRules={PASSWORD_RULES_IOS}
        returnKeyType="go"
        onSubmitEditing={submit}
        maxLength={256}
      />
      <AgreeTerms
        checked={agreed}
        onToggle={() => { setAgreed((v) => !v); setServer((x) => ({ ...x, terms: null })); }}
        error={errors.terms}
      />
      {server.form && <Notice kind="error">{server.form}</Notice>}
      <Button title={t('sign_up')} icon="person-add-outline" busy={busy} onPress={submit} />
      <View style={s.switchRow}>
        <Text style={s.switchText}>{t('have_account')}</Text>
        <Button title={t('sign_in')} variant="outline" icon="log-in-outline" onPress={onSignIn} />
      </View>
    </>
  );
}

// Sign-up needs the Terms of use and the Privacy policy agreed to (the server checks accept_terms).
// The box and the sentence toggle it; the two names in the sentence open the pages.
function AgreeTerms({ checked, onToggle, error }) {
  const { t, lang, C } = useApp();
  const s = useStyles(makeStyles);
  const names = { terms: t('agree_terms_link_terms'), privacy: t('agree_terms_link_privacy') };
  const parts = t('agree_terms').split(/\{(terms|privacy)\}/).map((part, i) => (i % 2 === 0 ? part : (
    <Text key={part} style={s.inlineLink} accessibilityRole="link" onPress={() => openLegal(part, lang)}>
      {names[part]}
    </Text>
  )));
  return (
    <View style={s.agree}>
      <View style={s.agreeRow}>
        <Pressable
          onPress={onToggle}
          hitSlop={10}
          accessibilityRole="checkbox"
          accessibilityState={{ checked }}
          accessibilityLabel={t('agree_terms', names)}
          accessibilityHint={error || undefined}
          style={[s.box, checked && s.boxOn, !!error && !checked && s.boxError]}
        >
          {checked && <Ionicons name="checkmark" size={17} color={C.accentInk} />}
        </Pressable>
        <Text style={s.agreeText} onPress={onToggle}>{parts}</Text>
      </View>
      {!!error && <Text style={s.agreeError} accessibilityLiveRegion="polite">{error}</Text>}
    </View>
  );
}

// An account a moderator blocked: it can't sign in, but its owner can still delete it for good,
// with the username or email just typed and its password (the same lockout as signing in).
function DeleteBanned({ identifier, onCancel, onDeleted }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const [password, setPassword] = useState('');
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pwError, setPwError] = useState(null);
  const [error, setError] = useState(null);

  const submit = async () => {
    setTried(true);
    if (busy || !password || !identifier) return;
    setBusy(true);
    setError(null);
    setPwError(null);
    try {
      await deleteBannedAccount(identifier, password);
      onDeleted();
    } catch (e) {
      if (e.code === 'invalid_credentials') setPwError(t('err_wrong_password'));
      else setError(errorText(t, e)); // account_locked, rate_limited, network…
      setBusy(false);
    }
  };

  return (
    <View style={s.stack}>
      <Notice kind="error">{t('delete_banned_body')}</Notice>
      <Text style={s.lead}>{identifier}</Text>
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
      {error && <Notice kind="error">{error}</Notice>}
      <Button title={t('delete_account_confirm')} icon="trash-outline" busy={busy} onPress={submit} />
      <TextLink title={t('cancel')} onPress={onCancel} disabled={busy} />
    </View>
  );
}

// After sign-up. The server answers the same whether or not the email already had an account.
function CheckEmail({ email, onSignIn }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const resend = useResend(email);
  return (
    <>
      <Ionicons name="mail-unread-outline" size={34} color={C.accentText} />
      <Text style={s.lead}>{t('check_email', { email })}</Text>
      <Button title={t('sign_in')} icon="log-in-outline" onPress={onSignIn} />
      <Button
        title={t('resend_email')}
        icon="mail-outline"
        variant="outline"
        busy={resend.busy}
        disabled={resend.resting}
        onPress={resend.resend}
      />
      {resend.note && <Notice kind={resend.note.kind}>{resend.note.text}</Notice>}
    </>
  );
}

// The reset itself happens on the website (the emailed link opens account.html).
function Forgot({ initialEmail, onBack }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const [email, setEmail] = useState(initialEmail);
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState(null);

  const submit = async () => {
    setTried(true);
    if (busy || !validEmail(email)) return;
    setBusy(true);
    setError(null);
    try {
      await requestPasswordReset(normalizeEmail(email));
      setSent(true);
    } catch (e) {
      setError(errorText(t, e));
    } finally {
      setBusy(false);
    }
  };

  if (sent) {
    return (
      <>
        <Notice>{t('reset_sent')}</Notice>
        <Text style={s.lead}>{t('reset_next')}</Text>
        <Button title={t('back_to_sign_in')} icon="arrow-back" variant="outline" onPress={onBack} />
      </>
    );
  }
  return (
    <>
      <Text style={s.lead}>{t('forgot_body')}</Text>
      <Field
        label={t('email')}
        error={tried && !validEmail(email) ? t('err_bad_email') : null}
        value={email}
        onChangeText={setEmail}
        keyboardType="email-address"
        textContentType="emailAddress"
        autoComplete="email"
        returnKeyType="send"
        onSubmitEditing={submit}
        maxLength={254}
      />
      {error && <Notice kind="error">{error}</Notice>}
      <Button title={t('send_link')} icon="mail-outline" busy={busy} onPress={submit} />
      <TextLink title={t('back_to_sign_in')} onPress={onBack} />
    </>
  );
}

// Signed in, email not confirmed yet: resend the link, or re-check once it was opened.
// Also used on the account screen.
export function ConfirmEmail({ user }) {
  const { t } = useApp();
  const s = useStyles(makeStyles);
  const { refresh } = useAuth();
  const resend = useResend(user.email);
  const [checking, setChecking] = useState(false);
  const [note, setNote] = useState(null);

  const check = async () => {
    setChecking(true);
    setNote(null);
    try {
      const u = await refresh();
      if (u && !u.email_verified) setNote(t('not_confirmed_yet'));
    } catch (e) {
      setNote(errorText(t, e));
    } finally {
      setChecking(false);
    }
  };

  return (
    <View style={s.stack}>
      <Text style={s.lead}>{t('confirm_email_body', { email: user.email })}</Text>
      {note && <Notice kind="error">{note}</Notice>}
      <Button title={t('i_confirmed')} icon="checkmark" busy={checking} onPress={check} />
      <Button
        title={t('resend_email')}
        icon="mail-outline"
        variant="outline"
        busy={resend.busy}
        disabled={resend.resting}
        onPress={resend.resend}
      />
      {resend.note && <Notice kind={resend.note.kind}>{resend.note.text}</Notice>}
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
  body: { paddingTop: 22, paddingLeft: 20, paddingRight: 16, gap: 16 },
  stack: { gap: 14 },
  lead: { ...type.body, color: C.ink },
  small: { ...type.small, color: C.muted },
  why: { borderLeftWidth: 3, borderLeftColor: C.accent, paddingLeft: 14, paddingVertical: 4, gap: 4 },
  orRow: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  orLine: { flex: 1, height: StyleSheet.hairlineWidth, backgroundColor: C.rule },
  whyTitle: { ...type.h3, color: C.ink },
  switchRow: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap',
    marginTop: 8, paddingTop: 16, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: C.rule,
  },
  switchText: { ...type.body, color: C.ink2, flexShrink: 1 },
  agree: { gap: 6 },
  agreeRow: { flexDirection: 'row', alignItems: 'flex-start', gap: 12 },
  box: {
    width: 22, height: 22, marginTop: 2, borderWidth: 1.5, borderColor: C.ink, borderRadius: radius.sm,
    alignItems: 'center', justifyContent: 'center',
  },
  boxOn: { backgroundColor: C.accent, borderColor: C.accent },
  boxError: { borderColor: C.danger },
  agreeText: { ...type.body, color: C.ink, flex: 1 },
  inlineLink: { fontFamily: F.medium, textDecorationLine: 'underline' },
  agreeError: { ...type.small, fontFamily: F.medium, color: C.danger, paddingLeft: 34 },
  legal: {
    marginTop: 12, paddingTop: 16, borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: C.rule,
  },
});
