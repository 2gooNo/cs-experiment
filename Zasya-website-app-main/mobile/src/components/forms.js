import Ionicons from '@expo/vector-icons/Ionicons';
import { forwardRef, useEffect, useRef, useState } from 'react';
import { Linking, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { legalUrl, resendVerification } from '../api';
import { useApp, useStyles } from '../AppContext';
import { useAuth } from '../AuthContext';
import { F, radius, type } from '../theme';
import { PASSWORD_RULES, passwordFailures } from '../validation';
import { Button, Sheet, SheetItem } from './ui';

// Server or network error -> one sentence for the account forms.
const BAN_REASONS = ['spam', 'abuse', 'fake', 'other'];

export function errorText(t, e) {
  if (e.code === 'account_locked') {
    return t('err_account_locked', { min: Math.max(1, Math.ceil((e.data?.retry_after || 3600) / 60)) });
  }
  if (e.code === 'rate_limited') return t('err_too_many_attempts'); // err_rate_limited speaks of reports
  if (e.code === 'account_banned') { // with the moderator's reason and note, when the ban has them
    const reason = BAN_REASONS.includes(e.data?.ban_reason) ? t('ban_why', { reason: t(`ban_reason_${e.data.ban_reason}`) }) : '';
    const note = typeof e.data?.ban_note === 'string' ? e.data.ban_note : '';
    return [t('err_account_banned'), reason && note ? `${reason}. ${note}` : reason || note].filter(Boolean).join(' ');
  }
  const key = `err_${e.code}`;
  return t(key) !== key ? t(key) : t('err_generic', { msg: e.message });
}

// Labelled input with a hint or an error line underneath. `password` adds a show/hide toggle.
// Account fields never auto-capitalise or auto-correct.
export const Field = forwardRef(function Field({ label, hint, error, password, style, onFocus, onBlur, ...input }, ref) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const [focused, setFocused] = useState(false);
  const [shown, setShown] = useState(false);
  return (
    <View style={[s.field, style]}>
      <Text style={s.label}>{label}</Text>
      <View style={[s.inputRow, focused && s.inputFocus, !!error && s.inputError]}>
        <TextInput
          ref={ref}
          placeholderTextColor={C.muted}
          autoCapitalize="none"
          autoCorrect={false}
          spellCheck={false}
          {...input}
          secureTextEntry={!!password && !shown}
          onFocus={(e) => { setFocused(true); onFocus?.(e); }}
          onBlur={(e) => { setFocused(false); onBlur?.(e); }}
          style={s.input}
          accessibilityLabel={label}
          accessibilityHint={error || hint}
        />
        {password && (
          <Pressable
            onPress={() => setShown((v) => !v)}
            hitSlop={6}
            style={s.eye}
            accessibilityRole="button"
            accessibilityLabel={t(shown ? 'hide_password' : 'show_password')}
          >
            <Ionicons name={shown ? 'eye-off-outline' : 'eye-outline'} size={20} color={C.ink2} />
          </Pressable>
        )}
      </View>
      {error ? (
        <Text style={s.error} accessibilityLiveRegion="polite">{error}</Text>
      ) : hint ? (
        <Text style={s.hint}>{hint}</Text>
      ) : null}
    </View>
  );
});

// Live password policy. `strict` (after a submit attempt) marks unmet rules in the danger red;
// `serverFailed` adds codes the server reported that the phone didn't catch.
export function PasswordChecklist({ password, strict, serverFailed }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const failed = password ? [...passwordFailures(password), ...(serverFailed || [])] : PASSWORD_RULES;
  return (
    <View style={s.rules}>
      <Text style={s.rulesTitle}>{t('password_rules')}</Text>
      {PASSWORD_RULES.map((rule) => {
        const ok = !failed.includes(rule);
        const bad = !ok && strict;
        return (
          <View key={rule} style={s.rule} accessible accessibilityRole="checkbox" accessibilityState={{ checked: ok }}>
            <Ionicons
              name={ok ? 'checkmark-circle' : bad ? 'close-circle' : 'ellipse-outline'}
              size={16}
              color={ok ? C.ink : bad ? C.danger : C.muted}
            />
            <Text style={[s.ruleText, ok && s.ruleOk, bad && s.ruleBad]}>{t(`pw_rule_${rule}`)}</Text>
          </View>
        );
      })}
    </View>
  );
}

// Ruled note: 'info' (ink rule) or 'error' (danger rule on a pale red wash).
export function Notice({ kind = 'info', children }) {
  const s = useStyles(makeStyles);
  return (
    <View
      style={[s.notice, kind === 'error' ? s.noticeError : s.noticeInfo]}
      accessibilityRole={kind === 'error' ? 'alert' : undefined}
      accessibilityLiveRegion="polite"
    >
      <Text style={s.noticeText}>{children}</Text>
    </View>
  );
}

// `expanded` (true/false) makes it the toggle of a section that opens and closes.
export function TextLink({ title, onPress, disabled, style, expanded }) {
  const s = useStyles(makeStyles);
  return (
    <Pressable
      onPress={onPress}
      disabled={disabled}
      hitSlop={8}
      accessibilityRole="button"
      accessibilityState={{ disabled: !!disabled, ...(expanded !== undefined && { expanded: !!expanded }) }}
      style={[{ alignSelf: 'flex-start' }, style]}
    >
      {({ pressed }) => <Text style={[s.link, (pressed || disabled) && { opacity: 0.55 }]}>{title}</Text>}
    </Pressable>
  );
}

// The Privacy policy, Terms of use and Support pages on the Zasya website, opened in the phone's
// browser. Support names the company that runs Zasya and how to reach it (App Review 1.2, 1.5).
export const openLegal = (page, lang) => Linking.openURL(legalUrl(page, lang)).catch(() => {});

export function LegalLinks({ style }) {
  const { t, lang } = useApp();
  const s = useStyles(makeStyles);
  return (
    <View style={[s.legal, style]}>
      <TextLink title={t('privacy_policy')} onPress={() => openLegal('privacy', lang)} />
      <TextLink title={t('terms_of_use')} onPress={() => openLegal('terms', lang)} />
      <TextLink title={t('support')} onPress={() => openLegal('support', lang)} />
    </View>
  );
}

// Accounts from before the terms (and App Review's, made on the command line) agree to the Terms of
// use and the Privacy policy once before they report or like: the server answers 403
// terms_required until they have (AuthContext needsTerms). `ask()` opens a sheet with both pages
// and resolves true once the server has the agreement, false when it is closed; render `sheet`
// in the screen that asks. A sheet is a modal: open the next one only after it has slid away.
export function useTermsGate() {
  const { t, lang } = useApp();
  const s = useStyles(makeStyles);
  const { acceptTerms } = useAuth();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const pending = useRef(null);
  useEffect(() => () => pending.current?.(false), []);

  const finish = (ok) => {
    const resolve = pending.current;
    pending.current = null;
    setOpen(false);
    resolve?.(ok);
  };
  const ask = () => new Promise((resolve) => {
    pending.current?.(false);
    pending.current = resolve;
    setError(null);
    setOpen(true);
  });
  const agree = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await acceptTerms();
      finish(true);
    } catch (e) {
      setError(errorText(t, e));
    } finally {
      setBusy(false);
    }
  };

  const sheet = (
    <Sheet visible={open} title={t('terms_update_title')} onClose={() => { if (!busy) finish(false); }}>
      <Text style={s.sheetText}>{t('terms_update_body')}</Text>
      <SheetItem icon="document-text-outline" label={t('terms_of_use')} onPress={() => openLegal('terms', lang)} />
      <SheetItem icon="lock-closed-outline" label={t('privacy_policy')} onPress={() => openLegal('privacy', lang)} />
      {error && <View style={s.sheetGap}><Notice kind="error">{error}</Notice></View>}
      <Button title={t('terms_agree')} icon="checkmark" busy={busy} onPress={agree} style={s.sheetGap} />
      <Button title={t('cancel')} variant="outline" disabled={busy} onPress={() => finish(false)} style={s.sheetGapSmall} />
    </Sheet>
  );
  return { ask, sheet };
}

const RESEND_COOLDOWN_MS = 60000; // the server allows 3 emails an hour per address

// "Send the email again": sends, then shows a note and rests the button for a minute.
export function useResend(email) {
  const { t } = useApp();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null); // { kind, text }
  const [resting, setResting] = useState(false);
  const timer = useRef(null);
  useEffect(() => () => clearTimeout(timer.current), []);

  const resend = async () => {
    if (busy || resting || !email) return;
    setBusy(true);
    setNote(null);
    try {
      await resendVerification(email);
      setNote({ kind: 'info', text: t('email_sent') });
      setResting(true);
      timer.current = setTimeout(() => setResting(false), RESEND_COOLDOWN_MS);
    } catch (e) {
      setNote({ kind: 'error', text: errorText(t, e) });
    } finally {
      setBusy(false);
    }
  };
  return { resend, busy, note, resting };
}

const makeStyles = (C) => StyleSheet.create({
  field: { gap: 6 },
  label: { fontFamily: F.semi, fontSize: 13, lineHeight: 18, color: C.ink2 },
  inputRow: {
    flexDirection: 'row', alignItems: 'stretch', borderWidth: 1, borderColor: C.ruleStrong, borderRadius: radius.sm, backgroundColor: C.panel,
  },
  inputFocus: { borderColor: C.ink },
  inputError: { borderColor: C.danger },
  input: { flex: 1, paddingHorizontal: 12, paddingVertical: 10, fontFamily: F.body, fontSize: 16, color: C.ink },
  eye: { paddingHorizontal: 12, justifyContent: 'center' },
  hint: { ...type.small, color: C.muted },
  error: { ...type.small, fontFamily: F.medium, color: C.danger },
  rules: { gap: 4 },
  rulesTitle: { ...type.eyebrow, color: C.muted, marginBottom: 2 },
  rule: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  ruleText: { ...type.small, color: C.muted, flexShrink: 1 },
  ruleOk: { color: C.ink },
  ruleBad: { color: C.danger },
  notice: { borderLeftWidth: 3, paddingLeft: 14, paddingRight: 10, paddingVertical: 8 },
  noticeInfo: { borderLeftColor: C.ink },
  noticeError: { borderLeftColor: C.danger, backgroundColor: C.dangerWash },
  noticeText: { ...type.body, color: C.ink },
  link: { fontFamily: F.medium, fontSize: 14, lineHeight: 20, color: C.ink, textDecorationLine: 'underline' },
  legal: { flexDirection: 'row', flexWrap: 'wrap', columnGap: 20, rowGap: 10 },
  sheetText: { ...type.body, color: C.ink2, paddingVertical: 10 },
  sheetGap: { marginTop: 16 },
  sheetGapSmall: { marginTop: 8 },
});
