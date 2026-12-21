import { useEffect, useMemo, useRef } from 'react';
import { Animated, Keyboard, PanResponder, Pressable, StyleSheet, View } from 'react-native';
import { useStyles } from '../AppContext';
import { radius } from '../theme';

// The list sheet over the home map, with three resting heights: 'peek' (the header only), 'half'
// and 'full'. Core Animated + PanResponder only (no gesture library in the app).
//
// The sheet is always `heights.full` tall, anchored to the bottom of the screen, and slides by
// `translateY` (owned by the screen, which also moves the floating buttons with it): 0 at full,
// `full - peek` at peek. `top0` is the screen y of its top edge at full.
//
// At peek and half the whole sheet drags and its content does not scroll; at full only the grip and
// the header drag, and the content scrolls (`children(scrollEnabled)`). Horizontal swipes (the photo
// pager) never start a drag. With a screen reader on, `snaps` is just peek and full, and only the
// header drags.
export default function BottomSheet({
  heights, top0, snap, snaps, onSnap, translateY, header, children,
  label, stateLabel, hint, screenReader, reduceMotion, onHeaderLayout, onEscape,
}) {
  const s = useStyles(makeStyles);
  const pos = useRef(0);          // translateY as it is now (also during native animations)
  const headH = useRef(0);        // grip + header + rule: where a drag may start at full
  const dragging = useRef(false);
  const start = useRef(0);
  const startSnap = useRef(snap);
  const placed = useRef(false);   // false until the header was measured: placing doesn't animate
  const placeTimer = useRef(null);
  const live = useRef(null);      // the latest props, for the gesture handlers created once
  live.current = { heights, top0, snap, snaps, onSnap, screenReader, reduceMotion };

  useEffect(() => {
    const id = translateY.addListener(({ value }) => { pos.current = value; });
    return () => translateY.removeListener(id);
  }, [translateY]);

  const { pan, animateTo, step } = useMemo(() => {
    const y = (k) => live.current.heights.full - live.current.heights[k];
    const animateTo = (k) => {
      translateY.stopAnimation();
      if (live.current.reduceMotion) translateY.setValue(y(k));
      else Animated.spring(translateY, { toValue: y(k), useNativeDriver: true, speed: 16, bounciness: 0 }).start();
    };
    // One snap up (+1, towards full) or down (-1); 0 cycles peek → half → full → peek.
    const step = (dir) => {
      const L = live.current;
      const i = Math.max(0, L.snaps.indexOf(L.snap));
      const j = dir === 0 ? (i + 1) % L.snaps.length : Math.min(Math.max(i + dir, 0), L.snaps.length - 1);
      if (L.snaps[j] !== L.snap) L.onSnap(L.snaps[j]);
    };
    // vy: px per ms, positive downwards.
    const settle = (vy) => {
      dragging.current = false;
      const L = live.current;
      const projected = pos.current + vy * 180;
      const nearest = (list, to) => list.reduce((best, k) => (Math.abs(y(k) - to) < Math.abs(y(best) - to) ? k : best), list[0]);
      let target = nearest(L.snaps, projected);
      if (Math.abs(vy) > 1.1) {
        // A flick moves one snap in its direction (down = towards peek): one step from where the drag
        // started, or, when the finger already carried the sheet past that one, the next snap ahead
        // of where it is now. Never back against the flick; past the last snap, the nearest one.
        const down = vy > 0;
        const ahead = L.snaps.filter((k) => (down ? y(k) > pos.current + 1 : y(k) < pos.current - 1));
        if (ahead.length) {
          const from = L.snaps.indexOf(startSnap.current);
          const next = from < 0 ? null : L.snaps[Math.min(Math.max(from + (down ? -1 : 1), 0), L.snaps.length - 1)];
          target = ahead.includes(next) ? next : nearest(ahead, pos.current);
        }
      }
      if (target === L.snap) animateTo(target);
      else L.onSnap(target);
    };
    const vertical = (g) => Math.abs(g.dy) > 6 && Math.abs(g.dy) > Math.abs(g.dx) * 1.2;
    const wants = (_, g) => {
      if (!vertical(g)) return false;
      const L = live.current;
      if (L.snap !== 'full' && !L.screenReader) return true; // peek/half: anywhere on the sheet
      // full (or screen reader): grip/header only. Where the touch started is moveY - dy: PanResponder
      // fills in y0 only once a responder is granted (it is 0 while this is asked).
      return g.moveY - g.dy - (L.top0 + pos.current) <= headH.current;
    };
    const pan = PanResponder.create({
      onStartShouldSetPanResponder: () => false,
      onMoveShouldSetPanResponderCapture: wants, // capture: a vertical drag wins over rows and buttons
      onMoveShouldSetPanResponder: wants,
      onPanResponderGrant: () => {
        Keyboard.dismiss();
        dragging.current = true;
        start.current = pos.current; // synchronous: a stopAnimation callback comes late with the native driver
        startSnap.current = live.current.snap;
        translateY.stopAnimation();
      },
      onPanResponderMove: (_, g) => {
        const max = y('peek');
        let v = start.current + g.dy;
        if (v < 0) v *= 0.3; else if (v > max) v = max + (v - max) * 0.3; // rubber band past the ends
        translateY.setValue(v);
      },
      onPanResponderRelease: (_, g) => settle(g.vy),
      onPanResponderTerminate: () => settle(0),
      onPanResponderTerminationRequest: () => false,
    });
    return { pan, animateTo, step };
  }, [translateY]);

  // Place the sheet at its snap: at once until the header has been measured (the first heights are
  // an estimate), animated afterwards. Also runs when the heights change (text size, the detail's
  // header), so the sheet follows them.
  useEffect(() => {
    if (dragging.current) return;
    if (!placed.current) {
      translateY.setValue(heights.full - heights[snap]);
      return;
    }
    animateTo(snap);
  }, [snap, heights.peek, heights.half, heights.full]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => clearTimeout(placeTimer.current), []);

  const onA11yAction = (e) => {
    const name = e.nativeEvent.actionName;
    step(name === 'increment' ? 1 : name === 'decrement' ? -1 : 0);
  };

  return (
    <Animated.View
      style={[s.root, { height: heights.full, transform: [{ translateY }] }]}
      onAccessibilityEscape={onEscape}
      {...pan.panHandlers}
    >
      <View
        onLayout={(e) => {
          const h = e.nativeEvent.layout.height;
          headH.current = h;
          onHeaderLayout?.(h);
          // The screen re-renders with the measured heights first; animate only after that.
          if (!placed.current && !placeTimer.current) placeTimer.current = setTimeout(() => { placed.current = true; }, 120);
        }}
      >
        <Pressable
          style={s.grip}
          onPress={() => step(0)}
          accessibilityRole="adjustable"
          accessibilityLabel={`${label}, ${stateLabel}`}
          accessibilityHint={hint}
          accessibilityActions={[{ name: 'increment' }, { name: 'decrement' }, { name: 'activate' }]}
          onAccessibilityAction={onA11yAction}
        >
          <View style={s.gripBar} />
        </Pressable>
        {header}
        <View style={s.rule} />
      </View>
      <View
        style={s.content}
        accessibilityElementsHidden={snap === 'peek'}
        importantForAccessibility={snap === 'peek' ? 'no-hide-descendants' : 'auto'}
      >
        {children(snap === 'full' || !!screenReader)}
      </View>
    </Animated.View>
  );
}

const makeStyles = (C) => StyleSheet.create({
  root: {
    position: 'absolute', left: 0, right: 0, bottom: 0, backgroundColor: C.panel,
    borderTopLeftRadius: radius.lg, borderTopRightRadius: radius.lg,
    borderWidth: 1, borderBottomWidth: 0, borderColor: C.ink, overflow: 'hidden',
  },
  grip: { height: 32, alignSelf: 'stretch', alignItems: 'center', justifyContent: 'center' },
  gripBar: { width: 36, height: 4, borderRadius: 1, backgroundColor: C.muted },
  rule: { height: 2, backgroundColor: C.ink },
  content: { flex: 1 },
});
