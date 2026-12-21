import { Linking, Modal, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { legalUrl } from '../api';
import { useApp, useStyles } from '../AppContext';
import { F, type } from '../theme';
import { TextLink } from './forms';
import { Button } from './ui';

const REMOVAL_REASONS = ['not_hazard', 'person', 'inappropriate', 'fake', 'duplicate', 'wrong_place', 'other'];
const KINDS = ['report_hidden', 'report_deleted', 'issue_deleted'];

// What a moderator did to this account's posts, and why (the account's `notices`, from /api/auth/me).
// Shown once; "Got it" calls onSeen with their ids.
export default function NoticeSheet({ notices, onSeen }) {
  const { t, lang } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const list = (notices || []).filter((n) => KINDS.includes(n?.kind));
  const done = () => onSeen(list.map((n) => n.id));
  return (
    <Modal visible={list.length > 0} animationType="slide" presentationStyle="pageSheet" onRequestClose={done}>
      <View style={[s.root, { paddingBottom: insets.bottom + 16 }]}>
        <Text style={s.title} accessibilityRole="header">{t('notice_title')}</Text>
        <ScrollView contentContainerStyle={s.list}>
          {list.map((n) => {
            const what = [n.issue_id != null ? `#${n.issue_id}` : '', (n.tags || []).map(t.tag).join(', ')]
              .filter(Boolean).join(' · ');
            const date = n.created_at ? new Date(n.created_at).toLocaleDateString(lang === 'mn' ? 'mn-MN' : 'en-GB') : '';
            return (
              <View key={n.id} style={s.item}>
                <Text style={s.head}>{t(`notice_${n.kind}`)}</Text>
                <Text style={s.meta}>{[what, date].filter(Boolean).join(' · ')}</Text>
                {!!n.description && <Text style={s.quote}>“{n.description}”</Text>}
                {REMOVAL_REASONS.includes(n.reason) && (
                  <Text style={s.body}>{t('notice_why', { reason: t(`rm_reason_${n.reason}`) })}</Text>
                )}
                {!!n.note && <Text style={s.note}>{n.note}</Text>}
              </View>
            );
          })}
          <Text style={s.meta}>{t('notice_rules')}</Text>
          <TextLink title={t('terms_of_use')} onPress={() => Linking.openURL(legalUrl('terms', lang))} />
        </ScrollView>
        <Button title={t('notice_ok')} onPress={done} />
      </View>
    </Modal>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.panel, paddingHorizontal: 20, paddingTop: 24, gap: 12 },
  title: { ...type.h2, color: C.ink },
  list: { gap: 16, paddingBottom: 12 },
  item: { gap: 4, paddingBottom: 14, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule },
  head: { fontFamily: F.semi, fontSize: 16, color: C.ink },
  meta: { ...type.small, color: C.muted },
  quote: { ...type.small, color: C.ink2, fontStyle: 'italic' },
  body: { ...type.body, color: C.ink },
  note: { ...type.body, color: C.ink2 },
});
