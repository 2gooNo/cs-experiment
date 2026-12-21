import Ionicons from '@expo/vector-icons/Ionicons';
import { memo, useCallback } from 'react';
import { ActivityIndicator, FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useApp, useStyles } from '../AppContext';
import { fmtCount, LIST_CAP } from '../filters';
import { radius, type } from '../theme';
import { TextLink } from './forms';
import { Button, Eyebrow, FAIL_TEXT, IssueCard, LoadFailed } from './ui';

// Line 1 of the sheet header: how many issues, in the visible area once the map has said what
// that is. Also what is announced after the filters change.
export function countText(t, { issues, error, bboxKnown, visibleCount, total }) {
  if (issues == null) return t(error ? 'load_error' : 'loading');
  // All of a capped list in view reads 1000+, like the total.
  if (bboxKnown) return visibleCount ? t.count('n_in_area', visibleCount, { n: fmtCount(visibleCount) }) : t('none_in_area');
  return t.count('n_issues', total, { n: fmtCount(total) });
}

// The list sheet's header: the count, then one line that hints, warns, or offers the rest.
export function IssueListHeader({
  issues, visibleCount, total, bboxKnown, capped, loading, error, failCause, snap, onShowAll, onRetry, onRefresh, countRef,
}) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const outside = total - visibleCount;
  let line2 = null;
  if (issues == null && error) line2 = <TextLink title={t('refresh')} onPress={onRetry} disabled={loading} />;
  else if (snap === 'peek') line2 = <Text style={s.line2}>{t('sheet_hint')}</Text>;
  else if (capped) line2 = <Text style={s.line2}>{t('list_capped', { n: LIST_CAP })}</Text>;
  else if (bboxKnown && outside > 0) {
    line2 = (
      <>
        <Text style={s.line2}>{`${t.count('n_outside', outside)} · `}</Text>
        <TextLink title={t('show_all')} onPress={onShowAll} />
      </>
    );
  }
  return (
    <View style={s.head}>
      <View style={s.line1}>
        <Text ref={countRef} style={s.count} accessibilityRole="header" numberOfLines={2}>
          {countText(t, { issues, error, bboxKnown, visibleCount, total })}
        </Text>
        {/* Refresh: the same as pulling the list down, which only works with the sheet open full. */}
        {loading ? <ActivityIndicator size="small" color={C.accent} style={s.refresh} /> : !!onRefresh && (
          <Pressable
            onPress={onRefresh}
            hitSlop={10}
            style={({ pressed }) => [s.refresh, pressed && { opacity: 0.5 }]}
            accessibilityRole="button"
            accessibilityLabel={t('refresh')}
          >
            <Ionicons name="refresh" size={20} color={C.ink2} />
          </Pressable>
        )}
      </View>
      {/* Always one line at least, so the header (and the sheet's peek) keeps its height. */}
      <View style={s.line2Row}>{line2}</View>
      {/* The list loaded once, then a reload failed: keep showing it, say why, and offer a
          Refresh button in the middle (the connection coming back also refreshes it). */}
      {!!error && !!issues && (
        <View style={s.stale} accessibilityRole="alert">
          <View style={s.staleRow}>
            <Ionicons name={failCause === 'server' ? 'alert-circle-outline' : 'cloud-offline-outline'} size={16} color={C.ink2} />
            <Text style={s.staleText}>{t((FAIL_TEXT[failCause] || FAIL_TEXT.connect)[0])}</Text>
          </View>
          <Button title={t('refresh')} icon="refresh" onPress={onRetry} busy={loading} style={s.staleBtn} />
        </View>
      )}
    </View>
  );
}

// `rowRefs` (a ref to a Map): each row on screen registers its view under the issue's id.
const IssueRow = memo(function IssueRow({ issue, rank, onSelect, rowRefs }) {
  const { id } = issue;
  const setRef = useCallback((el) => {
    if (!rowRefs) return;
    if (el) rowRefs.current.set(id, el);
    else rowRefs.current.delete(id);
  }, [rowRefs, id]);
  return <IssueCard ref={setRef} issue={issue} rank={rank} onPress={() => onSelect(issue)} />;
});

// The severity key, as the first row of the list (it scrolls away with it). The last cell is the
// small accent dot an open pin wears while a fix photo is being checked.
function Legend() {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const keys = [[C.sev[0], '1'], [C.sev[1], '2–4'], [C.sev[2], '5–9'], [C.sev[3], '10+'], [C.done, t('legend_fixed')]];
  return (
    <View style={s.legend}>
      <Eyebrow>{t('legend_title')}</Eyebrow>
      {keys.map(([color, label]) => (
        <View key={label} style={s.legendCell}>
          <View style={[s.swatch, { backgroundColor: color }]} />
          <Text style={s.legendText}>{label}</Text>
        </View>
      ))}
      <View style={s.legendCell}>
        <View style={s.pendingDot} />
        <Text style={s.legendText}>{t('legend_pending')}</Text>
      </View>
    </View>
  );
}

// The issues in the visible area (or all of them before the map has reported its area).
// `rowRefs` (optional): filled with the rows on screen, by issue id (see IssueRow).
export default function IssueList({
  data, ranked, scrollEnabled, refreshing, onRefresh, onSelect, issues, total, bboxKnown, capped,
  error, failCause, loading, onRetry, onShowAll, hidden, bottomPad, rowRefs,
}) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const renderItem = useCallback(
    ({ item, index }) => <IssueRow issue={item} rank={ranked ? index + 1 : null} onSelect={onSelect} rowRefs={rowRefs} />,
    [ranked, onSelect, rowRefs],
  );

  let empty;
  if (issues == null && !error) empty = <ActivityIndicator style={{ marginTop: 24 }} color={C.accent} />;
  else if (issues == null) empty = <LoadFailed cause={failCause} onRefresh={onRetry} busy={loading} />;
  else if (total === 0) empty = <Text style={s.empty}>{t('empty')}</Text>;
  else {
    // Nothing in this part of the map, but there are results elsewhere.
    empty = (
      <View style={s.elsewhere}>
        <Text style={s.elsewhereText}>
          {capped ? t('list_capped', { n: LIST_CAP }) : t.count('n_outside', total, { n: fmtCount(total) })}
        </Text>
        <Button title={t('show_all_on_map')} variant="outline" onPress={onShowAll} style={s.elsewhereBtn} />
      </View>
    );
  }

  return (
    <FlatList
      data={data}
      keyExtractor={(i) => String(i.id)}
      renderItem={renderItem}
      extraData={ranked}
      scrollEnabled={scrollEnabled}
      keyboardShouldPersistTaps="handled"
      keyboardDismissMode="on-drag"
      refreshControl={(
        <RefreshControl refreshing={refreshing} onRefresh={onRefresh} enabled={scrollEnabled} tintColor={C.accent} colors={[C.accent]} />
      )}
      initialNumToRender={8}
      maxToRenderPerBatch={8}
      windowSize={7}
      removeClippedSubviews={false} // clipping is unreliable inside a translated parent
      contentContainerStyle={{ paddingBottom: bottomPad + 24 }}
      ListHeaderComponent={<Legend />}
      ListEmptyComponent={empty}
      accessibilityElementsHidden={!!hidden}
      importantForAccessibility={hidden ? 'no-hide-descendants' : 'auto'}
    />
  );
}

const makeStyles = (C) => StyleSheet.create({
  head: { paddingHorizontal: 18, paddingTop: 2, paddingBottom: 10, gap: 2 },
  line1: { flexDirection: 'row', alignItems: 'center', gap: 10 },
  count: { ...type.h3, color: C.ink, flex: 1 },
  refresh: { width: 28, height: 28, alignItems: 'center', justifyContent: 'center' },
  line2Row: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', minHeight: 20 },
  line2: { ...type.small, color: C.muted },
  stale: {
    alignItems: 'center', gap: 8, marginTop: 8, paddingVertical: 10, paddingHorizontal: 12,
    backgroundColor: C.dangerWash, borderRadius: radius.md,
  },
  staleRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6 },
  staleText: { ...type.small, color: C.ink, flexShrink: 1, textAlign: 'center' },
  staleBtn: { paddingVertical: 7, minWidth: 140 },
  legend: {
    flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', rowGap: 6, columnGap: 14,
    paddingVertical: 8, paddingHorizontal: 18,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  legendCell: { flexDirection: 'row', alignItems: 'center', gap: 5 },
  swatch: { width: 10, height: 10, borderRadius: 2 },
  pendingDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: C.accent },
  legendText: { ...type.small, color: C.ink2 },
  empty: { ...type.body, color: C.muted, paddingVertical: 40, paddingLeft: 58, paddingRight: 24 },
  elsewhere: { paddingVertical: 28, paddingHorizontal: 24, gap: 14, alignItems: 'flex-start' },
  elsewhereText: { ...type.body, color: C.muted },
  elsewhereBtn: { alignSelf: 'flex-start' },
});
