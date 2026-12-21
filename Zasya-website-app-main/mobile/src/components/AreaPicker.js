import Ionicons from '@expo/vector-icons/Ionicons';
import { useEffect, useMemo, useRef } from 'react';
import { AccessibilityInfo, Pressable, StyleSheet, Text, View } from 'react-native';
import { useApp, useStyles } from '../AppContext';
import { F, type } from '../theme';

// The area choice inside the Filters sheet: a page of the sheet (never a second modal over it).
// AreaPickerHead replaces the sheet's title while it shows; picking an area or going back returns
// to the filters with the rest of the draft kept.
export function AreaPickerHead({ onBack }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const title = useRef(null);
  // A screen reader starts reading the new page from its title.
  useEffect(() => {
    const timer = setTimeout(() => { if (title.current) AccessibilityInfo.sendAccessibilityEvent(title.current, 'focus'); }, 150);
    return () => clearTimeout(timer);
  }, []);
  return (
    <View style={s.pickerHead}>
      <Pressable onPress={onBack} style={s.back} accessibilityRole="button" accessibilityLabel={t('back')}>
        <Ionicons name="chevron-back" size={24} color={C.ink} />
      </Pressable>
      <Text ref={title} style={s.pickerTitle} accessibilityRole="header">{t('area')}</Text>
    </View>
  );
}

// All areas, then Ulaanbaatar (the whole city and each district), then the aimags. Plain views, not a
// SectionList: the list is short and sits inside the sheet's ScrollView.
export default function AreaPicker({ areas, value, onPick }) {
  const { t, C } = useApp();
  const s = useStyles(makeStyles);
  const sections = useMemo(() => {
    const city = [], aimags = [];
    for (const [prov, districts] of Object.entries(areas || {})) {
      if (districts.length) {
        city.push({ value: prov, label: `${t.place(prov)} · ${t('all_districts')}` });
        districts.forEach((d) => city.push({ value: `${prov}|${d}`, label: t.area({ province: prov, district: d }) }));
      } else {
        aimags.push({ value: prov, label: t.place(prov) });
      }
    }
    return [
      { title: '', data: [{ value: '', label: t('all_areas') }] },
      { title: t.place('Ulaanbaatar'), data: city },
      { title: t('aimags'), data: aimags },
    ].filter((sec) => sec.data.length);
  }, [areas, t]);

  return (
    <View>
      {sections.map((sec) => (
        <View key={sec.title || 'all'}>
          {!!sec.title && <Text style={s.section} accessibilityRole="header">{sec.title}</Text>}
          {sec.data.map((item) => {
            const on = item.value === value;
            return (
              <Pressable
                key={item.value || 'all'}
                onPress={() => onPick(item.value)}
                style={({ pressed }) => [s.areaItem, pressed && { backgroundColor: C.fill }]}
                accessibilityRole="button"
                accessibilityState={{ selected: on }}
              >
                <Text style={[s.areaText, on && { color: C.accentText, fontFamily: F.semi }]}>{item.label}</Text>
                {on && <Ionicons name="checkmark" size={20} color={C.accentText} />}
              </Pressable>
            );
          })}
        </View>
      ))}
    </View>
  );
}

// The sheet pads its body 20 left / 16 right: the section bands reach its edges.
const makeStyles = (C) => StyleSheet.create({
  pickerHead: { flexDirection: 'row', alignItems: 'center', gap: 2, marginTop: -9, marginLeft: -12, paddingBottom: 1 },
  back: { width: 44, height: 44, alignItems: 'center', justifyContent: 'center' },
  pickerTitle: { ...type.h3, color: C.ink, flex: 1 },
  section: {
    ...type.eyebrow, color: C.muted, backgroundColor: C.fill,
    marginLeft: -20, marginRight: -16, paddingLeft: 20, paddingRight: 16, paddingVertical: 7,
  },
  areaItem: {
    flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 12, paddingVertical: 13, paddingRight: 4,
    borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: C.rule,
  },
  areaText: { ...type.body, color: C.ink, flexShrink: 1 },
});
