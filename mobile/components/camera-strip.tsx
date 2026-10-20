import { StyleSheet, Text, View } from 'react-native';

import { BackendImage } from '@/components/backend-image';
import { API_BASE_URL } from '@/constants/api';
import { MONO, UI } from '@/constants/ui';
import { usePolling } from '@/hooks/use-polling';

/** Kamery Spota — te same nazwy co camera_sources w backendzie. */
const CAMERAS = [
  { source: 'frontleft', label: 'Przód L' },
  { source: 'frontright', label: 'Przód P' },
  { source: 'left', label: 'Lewa' },
  { source: 'right', label: 'Prawa' },
  { source: 'back', label: 'Tył' },
] as const;

const REFRESH_MS = 1000;

/** Kafelki kamer: klatka z cyklu mapowania kamer, odświeżana w trakcie misji. */
export function CameraStrip({ active }: { active: boolean }) {
  const tick = usePolling(active, REFRESH_MS);

  return (
    <View style={styles.strip}>
      {CAMERAS.map(({ source, label }) => (
        <View key={source} style={styles.tile}>
          <BackendImage
            uri={tick > 0 ? `${API_BASE_URL}/exploration/camera/${source}/image.jpg?t=${tick}` : null}
            placeholder="brak widoku kamery"
            style={styles.image}
          />
          <Text style={styles.label}>{label}</Text>
        </View>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  image: {
    aspectRatio: 1,
    borderColor: UI.border,
    borderRadius: 8,
    borderWidth: 1,
    width: '100%',
  },
  label: {
    color: UI.textMuted,
    fontFamily: MONO,
    fontSize: 10,
    marginTop: 4,
    textAlign: 'center',
  },
  strip: {
    flexDirection: 'row',
    gap: 6,
    paddingBottom: 10,
    paddingHorizontal: 16,
  },
  tile: {
    flexBasis: 0,
    flexGrow: 1,
  },
});
