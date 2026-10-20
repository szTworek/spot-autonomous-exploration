import { useState } from 'react';
import { Image, StyleSheet, Text, View, type StyleProp, type ViewStyle } from 'react-native';

import { MONO, UI } from '@/constants/ui';

type BackendImageProps = {
  /** Pełny URL obrazka; null = nie pytamy backendu (od razu napis zastępczy). */
  uri: string | null;
  placeholder: string;
  style?: StyleProp<ViewStyle>;
};

/**
 * Obrazek z backendu (kamera, warstwa mapy). Gdy backend nie ma obrazu (404/409) albo
 * nie odpowiada, zamiast obrazka jest napis — tak samo w trybie real i mock.
 */
export function BackendImage({ uri, placeholder, style }: BackendImageProps) {
  // Wynik ostatniego ładowania — zmiana URL-a (odświeżenie) go nie zeruje, więc nie miga.
  const [loaded, setLoaded] = useState(false);
  const visible = uri !== null && loaded;

  return (
    <View style={[styles.frame, style]}>
      {uri !== null ? (
        <Image
          source={{ uri }}
          style={[StyleSheet.absoluteFill, !visible && styles.hidden]}
          resizeMode="contain"
          onLoad={() => setLoaded(true)}
          onError={() => setLoaded(false)}
        />
      ) : null}
      {!visible ? <Text style={styles.placeholder}>{placeholder}</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  frame: {
    alignItems: 'center',
    backgroundColor: UI.surface,
    justifyContent: 'center',
    overflow: 'hidden',
  },
  hidden: {
    opacity: 0,
  },
  placeholder: {
    color: UI.textFaint,
    fontFamily: MONO,
    fontSize: 10.5,
    paddingHorizontal: 6,
    textAlign: 'center',
  },
});
