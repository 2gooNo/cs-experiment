import Ionicons from '@expo/vector-icons/Ionicons';
import { Alert, Image, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useApp, useStyles } from '../AppContext';
import { Button } from '../components/ui';
import { deleteDraft, draftDaysLeft, useDrafts } from '../drafts';
import { timeAgo } from '../i18n';
import { F, radius, type } from '../theme';

// The reports saved with "Finish later": finish one (it opens in the report screen) or delete it.
export default function DraftsScreen({ onClose, onFinish }) {
  const { t, C, lang } = useApp();
  const s = useStyles(makeStyles);
  const insets = useSafeAreaInsets();
  const drafts = useDrafts();

  const remove = (d) => Alert.alert(t('draft_delete_q'), '', [
    { text: t('cancel'), style: 'cancel' },
    { text: t('delete'), style: 'destructive', onPress: () => deleteDraft(d.id).catch(() => {}) },
  ]);

  return (
    <View style={[s.root, { paddingBottom: insets.bottom }]}>
      <View style={s.head}>
        <Text style={s.title} accessibilityRole="header">{t('drafts_title')}</Text>
        <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel={t('close')}>
          <Ionicons name="close" size={26} color={C.ink} />
        </Pressable>
      </View>
      <ScrollView contentContainerStyle={s.body}>
        <Text style={s.help}>{t('drafts_help')}</Text>
        {drafts.length === 0 && <Text style={s.empty}>{t('drafts_empty')}</Text>}
        {drafts.map((d) => (
          <View key={d.id} style={s.row}>
            <Image source={{ uri: d.file }} style={s.thumb} />
            <View style={s.info}>
              <Text style={s.what} numberOfLines={1}>
                {d.tags?.length ? d.tags.map(t.tag).join(', ') : t('new_report')}
              </Text>
              {!!d.description && <Text style={s.desc} numberOfLines={2}>{d.description}</Text>}
              <Text style={s.when}>
                {timeAgo(d.takenAt, lang)} · {t('draft_days_left', { n: draftDaysLeft(d) })}
              </Text>
              <View style={s.actions}>
                <Button title={t('draft_finish')} icon="arrow-forward" onPress={() => onFinish(d)} style={s.finish} />
                <Pressable
                  onPress={() => remove(d)}
                  hitSlop={10}
                  style={s.trash}
                  accessibilityRole="button"
                  accessibilityLabel={t('delete')}
                >
                  <Ionicons name="trash-outline" size={20} color={C.ink2} />
                </Pressable>
              </View>
            </View>
          </View>
        ))}
      </ScrollView>
    </View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: { flex: 1, backgroundColor: C.panel },
  head: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 20, paddingTop: 18,
    paddingBottom: 12, borderBottomWidth: 2, borderBottomColor: C.ink,
  },
  title: { ...type.h2, color: C.ink },
  body: { padding: 20, gap: 16 },
  help: { ...type.small, color: C.muted },
  empty: { ...type.body, color: C.muted, paddingVertical: 24 },
  row: {
    flexDirection: 'row', gap: 12, paddingBottom: 16,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  thumb: { width: 84, height: 84, borderRadius: radius.sm, backgroundColor: C.fill },
  info: { flex: 1, gap: 3 },
  what: { fontFamily: F.semi, fontSize: 15, color: C.ink },
  desc: { ...type.small, color: C.ink2 },
  when: { ...type.small, color: C.muted },
  actions: { flexDirection: 'row', alignItems: 'center', gap: 14, marginTop: 6 },
  finish: { paddingVertical: 8 },
  trash: { padding: 4 },
});
