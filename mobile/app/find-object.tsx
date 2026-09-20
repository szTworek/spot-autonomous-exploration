import * as ImagePicker from 'expo-image-picker';
import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Alert, Image, Platform, Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { MONO, UI } from '@/constants/ui';
import { useMission } from '@/hooks/use-mission';
import type { TargetPhoto } from '@/types/mission';

const PICKER_OPTIONS: ImagePicker.ImagePickerOptions = {
  mediaTypes: ['images'],
  quality: 0.8,
  allowsEditing: true,
};

function toTargetPhoto(asset: ImagePicker.ImagePickerAsset): TargetPhoto {
  return {
    uri: asset.uri,
    fileName: asset.fileName ?? 'cel.jpg',
    fileSize: asset.fileSize ?? null,
    width: asset.width,
    height: asset.height,
  };
}

function formatSize(bytes: number | null): string {
  if (bytes === null) {
    return '—';
  }
  if (bytes < 1024 * 1024) {
    return `${Math.round(bytes / 1024)} kB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function FindObjectScreen() {
  const router = useRouter();
  const { targetPhoto, setTargetPhoto } = useMission();
  const [busy, setBusy] = useState(false);

  // launchCameraAsync nie jest wspierane na webie (docs Expo SDK 54).
  const cameraAvailable = Platform.OS !== 'web';

  async function pick(source: 'camera' | 'library') {
    setBusy(true);
    try {
      if (source === 'camera') {
        const permission = await ImagePicker.requestCameraPermissionsAsync();
        if (!permission.granted) {
          Alert.alert('Aparat', 'Brak zgody na użycie aparatu. Wybierz zdjęcie z galerii.');
          return;
        }
      }
      const result =
        source === 'camera'
          ? await ImagePicker.launchCameraAsync(PICKER_OPTIONS)
          : await ImagePicker.launchImageLibraryAsync(PICKER_OPTIONS);

      if (!result.canceled && result.assets.length > 0) {
        setTargetPhoto(toTargetPhoto(result.assets[0]));
      }
    } catch (error) {
      Alert.alert('Zdjęcie', error instanceof Error ? error.message : 'Nie udało się wybrać zdjęcia.');
    } finally {
      setBusy(false);
    }
  }

  const hasPhoto = targetPhoto !== null;

  function goToMenu() {
    // Po odświeżeniu strony nie ma historii nawigacji — wtedy router.back()
    // nic by nie zrobiło, więc wracamy do menu jawnie.
    if (router.canGoBack()) {
      router.back();
    } else {
      router.replace('/');
    }
  }

  return (
    <SafeAreaView style={styles.safeArea} edges={['top', 'bottom']}>
      <View style={styles.header}>
        <Pressable onPress={goToMenu} style={styles.backButton} accessibilityLabel="Wróć">
          <Text style={styles.backGlyph}>‹</Text>
        </Pressable>
        <View style={styles.headerText}>
          <Text style={styles.eyebrow}>{hasPhoto ? 'KROK 2 Z 2' : 'KROK 1 Z 2'}</Text>
          <Text style={styles.title}>{hasPhoto ? 'Cel misji' : 'Znajdź obiekt'}</Text>
        </View>
      </View>

      <View style={styles.content}>
        {hasPhoto ? null : (
          <Text style={styles.intro}>
            Wskaż zdjęcie przedmiotu, którego Spot ma szukać podczas eksploracji. Najlepiej ujęcie z
            bliska, na kontrastowym tle.
          </Text>
        )}

        {hasPhoto ? (
          <View style={styles.preview}>
            <Image source={{ uri: targetPhoto.uri }} style={styles.previewImage} resizeMode="cover" />
            <View style={styles.previewBadge}>
              <Text style={[styles.mono, { color: UI.text }]}>
                {targetPhoto.fileName} · {formatSize(targetPhoto.fileSize)}
              </Text>
            </View>
          </View>
        ) : (
          <View style={styles.placeholder}>
            <Text style={styles.placeholderGlyph}>▣</Text>
            <Text style={styles.placeholderText}>Brak zdjęcia celu</Text>
          </View>
        )}

        <View style={styles.actionRow}>
          {hasPhoto ? (
            <>
              <Pressable
                disabled={busy}
                onPress={() => pick(cameraAvailable ? 'camera' : 'library')}
                style={({ pressed }) => [styles.secondaryButton, pressed && styles.pressed]}>
                <Text style={styles.secondaryButtonText}>Zmień</Text>
              </Pressable>
              <Pressable
                onPress={() => setTargetPhoto(null)}
                style={({ pressed }) => [styles.dangerButton, pressed && styles.pressed]}>
                <Text style={styles.dangerButtonText}>Usuń</Text>
              </Pressable>
            </>
          ) : (
            <>
              <Pressable
                disabled={busy || !cameraAvailable}
                onPress={() => pick('camera')}
                style={({ pressed }) => [
                  styles.secondaryButton,
                  !cameraAvailable && styles.buttonDisabled,
                  pressed && styles.pressed,
                ]}>
                <Text style={styles.secondaryButtonText}>Zrób zdjęcie</Text>
              </Pressable>
              <Pressable
                disabled={busy}
                onPress={() => pick('library')}
                style={({ pressed }) => [styles.secondaryButton, pressed && styles.pressed]}>
                <Text style={styles.secondaryButtonText}>Z galerii</Text>
              </Pressable>
            </>
          )}
        </View>

        {cameraAvailable || hasPhoto ? null : (
          <Text style={styles.webHint}>Aparat jest niedostępny w przeglądarce — użyj galerii.</Text>
        )}

        {hasPhoto ? (
          <View style={styles.summary}>
            <Text style={[styles.mono, styles.summaryLabel]}>PODSUMOWANIE</Text>
            <View style={styles.summaryRow}>
              <Text style={styles.summaryKey}>Tryb</Text>
              <View style={styles.spacer} />
              <Text style={[styles.summaryValue, { color: UI.findAccent }]}>Znajdź obiekt</Text>
            </View>
            <View style={styles.summaryRow}>
              <Text style={styles.summaryKey}>Cel</Text>
              <View style={styles.spacer} />
              <Text style={[styles.mono, { color: UI.text }]}>{targetPhoto.fileName}</Text>
            </View>
            <View style={styles.summaryRow}>
              <Text style={styles.summaryKey}>Rozdzielczość</Text>
              <View style={styles.spacer} />
              <Text style={[styles.mono, { color: UI.text }]}>
                {targetPhoto.width} × {targetPhoto.height}
              </Text>
            </View>
          </View>
        ) : (
          <View style={styles.note}>
            <Text style={styles.noteText}>
              Bez zdjęcia nie da się uruchomić tego trybu. Potrzebujesz tylko mapy? Wróć i wybierz
              eksplorację terenu.
            </Text>
          </View>
        )}
      </View>

      <View style={styles.footer}>
        <Pressable
          disabled={!hasPhoto}
          onPress={() => router.push('/mission')}
          style={({ pressed }) => [
            styles.primaryButton,
            !hasPhoto && styles.primaryButtonDisabled,
            pressed && styles.pressed,
          ]}>
          <Text style={[styles.primaryButtonText, !hasPhoto && styles.primaryButtonTextDisabled]}>
            Dalej
          </Text>
        </Pressable>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  actionRow: {
    flexDirection: 'row',
    gap: 12,
  },
  backButton: {
    alignItems: 'center',
    height: 44,
    justifyContent: 'center',
    marginLeft: -10,
    width: 44,
  },
  backGlyph: {
    color: '#cbd5e1',
    fontSize: 30,
    lineHeight: 34,
  },
  buttonDisabled: {
    opacity: 0.4,
  },
  content: {
    flexGrow: 1,
    gap: 16,
    paddingHorizontal: 20,
    paddingTop: 6,
  },
  dangerButton: {
    alignItems: 'center',
    backgroundColor: UI.dangerBg,
    borderColor: UI.dangerBorder,
    borderRadius: 13,
    borderWidth: 1,
    flexBasis: 0,
    flexGrow: 1,
    justifyContent: 'center',
    minHeight: 50,
  },
  dangerButtonText: {
    color: UI.danger,
    fontSize: 15,
    fontWeight: '600',
  },
  eyebrow: {
    color: UI.findAccent,
    fontFamily: MONO,
    fontSize: 11,
    letterSpacing: 1.4,
  },
  footer: {
    padding: 20,
  },
  header: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 12,
    paddingBottom: 16,
    paddingHorizontal: 20,
    paddingTop: 12,
  },
  headerText: {
    flexGrow: 1,
    gap: 3,
  },
  intro: {
    color: UI.textMuted,
    fontSize: 14,
    lineHeight: 22,
  },
  mono: {
    fontFamily: MONO,
    fontSize: 12,
  },
  note: {
    backgroundColor: UI.findPanelBg,
    borderColor: UI.findBg,
    borderRadius: 12,
    borderWidth: 1,
    padding: 14,
  },
  noteText: {
    color: UI.findBody,
    fontSize: 12.5,
    lineHeight: 19,
  },
  placeholder: {
    alignItems: 'center',
    backgroundColor: '#161f2d',
    borderColor: '#3d4a61',
    borderRadius: 16,
    borderStyle: 'dashed',
    borderWidth: 2,
    gap: 12,
    height: 268,
    justifyContent: 'center',
  },
  placeholderGlyph: {
    color: '#475569',
    fontSize: 44,
  },
  placeholderText: {
    color: UI.textFaint,
    fontSize: 15,
    fontWeight: '500',
  },
  pressed: {
    opacity: 0.7,
  },
  preview: {
    borderColor: '#4a2b58',
    borderRadius: 16,
    borderWidth: 1,
    height: 268,
    overflow: 'hidden',
  },
  previewBadge: {
    backgroundColor: 'rgba(17, 24, 39, 0.82)',
    borderRadius: 8,
    bottom: 12,
    left: 12,
    paddingHorizontal: 10,
    paddingVertical: 5,
    position: 'absolute',
  },
  previewImage: {
    height: '100%',
    width: '100%',
  },
  primaryButton: {
    alignItems: 'center',
    backgroundColor: UI.start,
    borderRadius: 14,
    justifyContent: 'center',
    minHeight: 58,
  },
  primaryButtonDisabled: {
    backgroundColor: UI.disabledFill,
  },
  primaryButtonText: {
    color: '#ffffff',
    fontSize: 17,
    fontWeight: '700',
  },
  primaryButtonTextDisabled: {
    color: UI.textDisabled,
  },
  safeArea: {
    backgroundColor: UI.background,
    flex: 1,
  },
  secondaryButton: {
    alignItems: 'center',
    backgroundColor: UI.surface,
    borderColor: UI.border,
    borderRadius: 13,
    borderWidth: 1,
    flexBasis: 0,
    flexGrow: 1,
    justifyContent: 'center',
    minHeight: 50,
  },
  secondaryButtonText: {
    color: UI.text,
    fontSize: 15,
    fontWeight: '600',
  },
  spacer: {
    flexGrow: 1,
  },
  summary: {
    backgroundColor: UI.surface,
    borderColor: UI.border,
    borderRadius: 13,
    borderWidth: 1,
    gap: 11,
    padding: 16,
  },
  summaryKey: {
    color: UI.textMuted,
    fontSize: 13.5,
  },
  summaryLabel: {
    color: UI.textFaint,
    fontSize: 10.5,
    letterSpacing: 1.4,
  },
  summaryRow: {
    alignItems: 'baseline',
    flexDirection: 'row',
    gap: 10,
  },
  summaryValue: {
    fontSize: 13.5,
    fontWeight: '600',
  },
  title: {
    color: UI.text,
    fontSize: 22,
    fontWeight: '600',
  },
  webHint: {
    color: UI.textFaint,
    fontSize: 12,
    marginTop: -6,
  },
});
