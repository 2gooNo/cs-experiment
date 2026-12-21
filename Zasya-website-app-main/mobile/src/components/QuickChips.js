import { memo } from 'react';
import { ScrollView } from 'react-native';
import { useApp } from '../AppContext';
import { activeCount, quickTypes } from '../filters';
import { Chip } from './ui';

const SLOP = { top: 4, bottom: 4 };

// One sideways-scrolling row under the search bar: Filters · N, the sort, Open, and the most
// common types. Everything here applies at once (the Filters sheet is where choices are drafted).
export default memo(function QuickChips({ filters, meta, onOpenFilters, onOpenSort, onToggleOpen, onToggleTag }) {
  const { t } = useApp();
  const n = activeCount(filters);
  const sortName = t(`sort_${filters.sort}`);
  return (
    <ScrollView
      horizontal
      showsHorizontalScrollIndicator={false}
      keyboardShouldPersistTaps="handled"
      accessibilityRole="toolbar"
      accessibilityLabel={t('quick_filters')}
      contentContainerStyle={{ paddingHorizontal: 12, gap: 8, alignItems: 'center', height: 44 }}
    >
      <Chip
        variant="float"
        icon="options-outline"
        label={n ? `${t('filters')} · ${n}` : t('filters')}
        filled={n > 0}
        accessibilityLabel={n ? `${t('filters')}, ${t('n_active', { n })}` : t('filters')}
        onPress={onOpenFilters}
        hitSlop={SLOP}
      />
      <Chip
        variant="float"
        label={sortName}
        caret
        accessibilityLabel={t('sort_current', { name: sortName })}
        onPress={onOpenSort}
        hitSlop={SLOP}
      />
      <Chip
        variant="float"
        label={t(filters.status === 'fixed' ? 'status_fixed' : 'status_open')}
        selected={filters.status !== 'all'}
        onPress={onToggleOpen}
        hitSlop={SLOP}
      />
      {quickTypes(meta, filters.tags).map((tag) => (
        <Chip
          key={tag}
          variant="float"
          label={t.tag(tag)}
          selected={filters.tags.includes(tag)}
          onPress={() => onToggleTag(tag)}
          hitSlop={SLOP}
        />
      ))}
    </ScrollView>
  );
});
