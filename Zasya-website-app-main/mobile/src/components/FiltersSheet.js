import Ionicons from '@expo/vector-icons/Ionicons';
import { useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, Linking, Pressable, StyleSheet, Text, View } from 'react-native';
import { issuesCsvUrl, listIssues, listParams } from '../api';
import { useApp, useStyles } from '../AppContext';
import {
  activeCount, areaLabel, clearSheet, DAYS, DIALOG_TYPES, EXTRA_SORTS, fmtCount, hasMoreValues, MIN_REPORTS,
  PRIMARY_SORTS, STATUSES, tagCounts, typeOrder,
} from '../filters';
import { F, radius, type } from '../theme';
import AreaPicker, { AreaPickerHead } from './AreaPicker';
import { TextLink } from './forms';
import {
  Button, Chip, Eyebrow, Segmented, Sheet, SheetItem, TagChips, useA11yPrefs,
} from './ui';

// Lists the sheet fetched to count "Show N issues", by query: Show then uses the list it counted
// (no second request), and going back to an earlier choice costs nothing for a while.
const cache = new Map(); // query -> { at, list }
const CACHE_MS = 30000;
const CACHE_MAX = 6;
const PREVIEW_DELAY_MS = 300;
let cacheGen = 0; // a request started before clearPreviews() doesn't fill the cache again

// What this account may see changed (a block or unblock, signing in or out, a new or deleted
// report, a pull to refresh): forget the counted lists, so none of them comes back on Show.
export function clearPreviews() {
  cache.clear();
  cacheGen += 1;
}

// Types with open issues, then the other known ones; an applied type without open issues stays
// listed (last) so it can still be unselected here.
function typesFor(meta, applied) {
  const ranked = typeOrder(meta);
  return [...ranked, ...applied.filter((x) => !ranked.includes(x))];
}

// Every filter in one sheet. It edits a copy: Show applies it; X, the scrim, escape and Android
// back drop it. The button counts what the copy would show, as it changes.
export default function FiltersSheet({ visible, filters, issuesFor, issues, meta, onClose, onApply }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const { screenReader } = useA11yPrefs();
  const [draft, setDraft] = useState(filters);
  const [moreOpen, setMoreOpen] = useState(false);
  const [typesExpanded, setTypesExpanded] = useState(false);
  const [areaOpen, setAreaOpen] = useState(false);
  const [preview, setPreview] = useState(null); // { key, n, list } | { key, error } | null
  const [opened, setOpened] = useState(false);
  const showBtn = useRef(null);

  // Each opening starts from the applied filters (set while rendering, so no frame shows an old draft).
  if (visible && !opened) {
    setOpened(true);
    setDraft({ ...filters, tags: [...filters.tags] });
    setMoreOpen(hasMoreValues(filters));
    const all = typesFor(meta, filters.tags);
    setTypesExpanded(filters.tags.some((x) => all.indexOf(x) >= DIALOG_TYPES));
    setAreaOpen(false);
    setPreview(null);
  } else if (!visible && opened) setOpened(false);
  // The sheet never edits the search: one applied while it is open (the search bar's debounce)
  // carries over, so Show neither undoes it nor applies a list counted for the old text.
  else if (visible && draft.q !== filters.q) setDraft((d) => ({ ...d, q: filters.q }));

  const set = (patch) => setDraft((d) => ({ ...d, ...patch }));
  const key = listParams(draft).toString();

  useEffect(() => {
    if (!visible) return undefined;
    const k = listParams(draft).toString();
    // The applied filters: the list on screen already answers.
    if (k === listParams(filters).toString() && issuesFor === filters && issues) {
      setPreview({ key: k, n: issues.length, list: null });
      return undefined;
    }
    const hit = cache.get(k);
    if (hit && Date.now() - hit.at < CACHE_MS) {
      setPreview({ key: k, n: hit.list.length, list: hit.list });
      return undefined;
    }
    setPreview(null);
    const ctrl = new AbortController();
    const gen = cacheGen;
    const timer = setTimeout(() => listIssues(draft, { signal: ctrl.signal }).then((list) => {
      if (gen === cacheGen) {
        cache.set(k, { at: Date.now(), list });
        while (cache.size > CACHE_MAX) cache.delete(cache.keys().next().value);
      }
      setPreview({ key: k, n: list.length, list });
    }).catch((e) => { if (e.code !== 'aborted') setPreview({ key: k, error: true }); }), PREVIEW_DELAY_MS);
    return () => { clearTimeout(timer); ctrl.abort(); };
  }, [visible, draft]); // eslint-disable-line react-hooks/exhaustive-deps

  const order = typesFor(meta, filters.tags);
  const shown = typesExpanded ? order : order.slice(0, DIALOG_TYPES);
  const counts = tagCounts(meta);
  const toggleTag = (tag) => setDraft((d) => ({
    ...d, tags: d.tags.includes(tag) ? d.tags.filter((x) => x !== tag) : [...d.tags, tag],
  }));

  const clear = () => {
    setDraft(clearSheet(draft));
    // Clear disables itself: a screen reader carries on from the Show button.
    if (screenReader) setTimeout(() => { if (showBtn.current) AccessibilityInfo.sendAccessibilityEvent(showBtn.current, 'focus'); }, 100);
  };

  const ready = preview?.key === key && preview.n != null;
  const footer = areaOpen ? null : (
    <View style={s.footer}>
      <TextLink title={t('clear')} disabled={activeCount(draft) === 0} onPress={clear} style={s.clear} />
      {/* Pressable while it counts: without a counted list, the home screen loads the list itself. */}
      <Button
        ref={showBtn}
        style={s.show}
        title={ready ? t.count('show_n_issues', preview.n, { n: fmtCount(preview.n) }) : t('show_issues')}
        spinner={preview?.key !== key}
        onPress={() => onApply(draft, preview?.key === key ? preview.list : null)}
      />
    </View>
  );

  const close = (
    <Pressable onPress={onClose} style={s.x} accessibilityRole="button" accessibilityLabel={t('close')}>
      <Ionicons name="close" size={24} color={C.ink} />
    </Pressable>
  );

  return (
    <Sheet
      visible={visible}
      onClose={onClose}
      onBack={areaOpen ? () => setAreaOpen(false) : undefined}
      title={t('filters')}
      header={areaOpen ? <AreaPickerHead onBack={() => setAreaOpen(false)} /> : undefined}
      headerRight={close}
      page={areaOpen ? 'area' : 'main'}
      footer={footer}
    >
      {areaOpen ? (
        <AreaPicker areas={meta?.areas} value={draft.area} onPick={(area) => { set({ area }); setAreaOpen(false); }} />
      ) : (
        <>
          <View style={s.section}>
            <Eyebrow>{t('sort_by')}</Eyebrow>
            {/* No segment is checked while one of the other sort orders (More options) is chosen. */}
            <Segmented
              label={t('sort_by')}
              options={PRIMARY_SORTS.map((v) => ({ value: v, label: t(`sort_${v}`) }))}
              value={draft.sort}
              onChange={(sort) => set({ sort })}
            />
          </View>

          <View style={s.section}>
            <Eyebrow>{t('status')}</Eyebrow>
            <Segmented
              label={t('status')}
              options={STATUSES.map((v) => ({ value: v, label: t(`status_${v}`) }))}
              value={draft.status}
              onChange={(status) => set({ status })}
            />
          </View>

          <View style={s.section}>
            <Eyebrow>{t('type')}</Eyebrow>
            <TagChips tags={shown} selected={draft.tags} counts={counts} onToggle={toggleTag} />
            {order.length > DIALOG_TYPES && (
              <TextLink
                title={typesExpanded ? t('show_fewer') : t('n_more', { n: order.length - DIALOG_TYPES })}
                expanded={typesExpanded}
                onPress={() => setTypesExpanded((v) => !v)}
              />
            )}
          </View>

          <View style={s.section}>
            <Eyebrow>{t('area')}</Eyebrow>
            <Pressable
              onPress={() => setAreaOpen(true)}
              style={({ pressed }) => [s.areaRow, pressed && { backgroundColor: C.fill }]}
              accessibilityRole="button"
              accessibilityLabel={`${t('area')}: ${areaLabel(t, draft.area)}`}
            >
              <Ionicons name="location-outline" size={18} color={C.ink2} />
              <Text style={s.areaText} numberOfLines={1}>{areaLabel(t, draft.area)}</Text>
              <Ionicons name="chevron-down" size={16} color={C.muted} />
            </Pressable>
          </View>

          <Pressable
            onPress={() => setMoreOpen((v) => !v)}
            style={s.moreRow}
            accessibilityRole="button"
            accessibilityState={{ expanded: moreOpen }}
          >
            <Text style={s.moreText}>{t('more_options')}</Text>
            <Ionicons name={moreOpen ? 'chevron-up' : 'chevron-down'} size={18} color={C.ink} />
          </Pressable>

          {moreOpen && (
            <View style={s.more}>
              <View style={s.moreGroup}>
                <Eyebrow>{t('sort_more')}</Eyebrow>
                <View>
                  {EXTRA_SORTS.map((v) => (
                    <SheetItem key={v} label={t(`sort_${v}`)} checked={draft.sort === v} onPress={() => set({ sort: v })} />
                  ))}
                </View>
              </View>

              <View style={s.moreGroup}>
                <Eyebrow>{t('time')}</Eyebrow>
                <View style={s.chips}>
                  {DAYS.map((v) => (
                    <Chip key={v || 'any'} label={t(v ? `time_${v}` : 'time_any')} selected={draft.days === v} onPress={() => set({ days: v })} />
                  ))}
                </View>
              </View>

              <View style={s.moreGroup}>
                <Eyebrow>{t('min_reports')}</Eyebrow>
                <View style={s.chips}>
                  {MIN_REPORTS.map((v) => (
                    <Chip
                      key={v || 'any'}
                      label={v ? t('min_reports_n', { n: v }) : t('min_reports_any')}
                      selected={draft.minReports === v}
                      onPress={() => set({ minReports: v })}
                    />
                  ))}
                </View>
              </View>

              <View style={s.moreGroup}>
                <Button
                  title={t('export_csv')}
                  icon="download-outline"
                  variant="outline"
                  style={s.csv}
                  onPress={() => Linking.openURL(issuesCsvUrl(draft)).catch(() => {})}
                />
                <Text style={s.help}>{`${t('csv_help')} ${t('csv_opens_browser')}`}</Text>
              </View>
            </View>
          )}
        </>
      )}
    </Sheet>
  );
}

const makeStyles = (C) => StyleSheet.create({
  x: { width: 44, height: 44, borderRadius: radius.md, alignItems: 'center', justifyContent: 'center' },
  section: { gap: 10, paddingVertical: 14, borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule },
  areaRow: {
    flexDirection: 'row', alignItems: 'center', gap: 10, minHeight: 48, paddingHorizontal: 12,
    borderWidth: 1, borderColor: C.ruleStrong, borderRadius: radius.sm,
  },
  areaText: { ...type.body, color: C.ink, flex: 1 },
  moreRow: {
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 12, minHeight: 48,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  moreText: { fontFamily: F.semi, fontSize: 15, color: C.ink },
  more: { paddingBottom: 8 },
  moreGroup: { gap: 8, paddingTop: 16 },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  csv: { alignSelf: 'flex-start' },
  help: { ...type.small, color: C.muted },
  footer: { flexDirection: 'row', alignItems: 'center', gap: 16, paddingVertical: 12 },
  clear: { alignSelf: 'center' },
  show: { flex: 1 },
});
