import { Pressable, StyleSheet, Text, View } from 'react-native';

import { MONO, UI } from '@/constants/ui';

/** live = mapa rysowana w aplikacji z WebSocketa; reszta = PNG z /exploration/map.png?layer=… */
export type MapLayer = 'live' | 'colour' | 'probability' | 'belief';

const LAYERS: { key: MapLayer; label: string }[] = [
  { key: 'live', label: 'Mapa' },
  { key: 'colour', label: 'Kolory' },
  { key: 'probability', label: 'P(obiekt)' },
  { key: 'belief', label: 'Przeszukanie' },
];

type MapLayerTabsProps = {
  value: MapLayer;
  onChange: (layer: MapLayer) => void;
};

export function MapLayerTabs({ value, onChange }: MapLayerTabsProps) {
  return (
    <View style={styles.row}>
      {LAYERS.map(({ key, label }) => {
        const selected = key === value;
        return (
          <Pressable
            key={key}
            onPress={() => onChange(key)}
            style={[styles.tab, selected && styles.tabSelected]}
            accessibilityRole="button"
            accessibilityState={{ selected }}>
            <Text style={[styles.tabText, selected && styles.tabTextSelected]}>{label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: 'row',
    gap: 6,
    paddingBottom: 10,
    paddingHorizontal: 16,
  },
  tab: {
    alignItems: 'center',
    backgroundColor: UI.surface,
    borderColor: UI.border,
    borderRadius: 14,
    borderWidth: 1,
    flexBasis: 0,
    flexGrow: 1,
    paddingVertical: 6,
  },
  tabSelected: {
    backgroundColor: UI.surfaceRaised,
    borderColor: UI.textMuted,
  },
  tabText: {
    color: UI.textMuted,
    fontFamily: MONO,
    fontSize: 11,
  },
  tabTextSelected: {
    color: UI.text,
  },
});
