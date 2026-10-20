import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Alert, Image, Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { BackendImage } from '@/components/backend-image';
import { CameraStrip } from '@/components/camera-strip';
import { ExplorationMap } from '@/components/exploration-map';
import { MapLayerTabs, type MapLayer } from '@/components/map-layer-tabs';
import { API_BASE_URL, EXPLORATION_STREAM_URL } from '@/constants/api';
import { MONO, UI } from '@/constants/ui';
import { useExplorationStream } from '@/hooks/use-exploration-stream';
import { useMission } from '@/hooks/use-mission';
import { usePolling } from '@/hooks/use-polling';
import { confirmAction } from '@/lib/confirm';
import { pingBackend, runHelloSpot } from '@/services/diagnostics-api';
import { startExploration, stopExploration } from '@/services/exploration-api';
import type { ExplorationStatus, SearchInfo, StatusMessage } from '@/types/exploration';
import { MISSION_MODE_LABELS } from '@/types/mission';

const ACTIVE_STATUSES: ExplorationStatus[] = ['connecting', 'running'];

const LAYER_REFRESH_MS = 2000;

const SEARCH_TEXT: Record<SearchInfo['mode'], string> = {
  EXPLORE: 'Szukanie: przeszukuję teren.',
  VERIFY: 'Szukanie: sprawdzam podejrzany obiekt.',
  FOUND: 'Obiekt znaleziony.',
};

function searchNote(search: SearchInfo | null | undefined, statusMessage: StatusMessage): string {
  const parts: string[] = [];
  if (search) {
    parts.push(SEARCH_TEXT[search.mode]);
    if (search.target) {
      parts.push(
        `Cel x ${search.target[0].toFixed(2)} y ${search.target[1].toFixed(2)}, P=${search.probability.toFixed(2)}.`
      );
    }
  }
  if (statusMessage.vision === 'off' && statusMessage.mode !== 'mock') {
    parts.push('Wykrywanie obiektu wyłączone (VISION=off) — robot tylko eksploruje teren.');
  }
  return parts.length > 0 ? parts.join(' ') : 'Szukanie obiektu rusza po starcie misji.';
}

const STATUS_TEXT: Record<ExplorationStatus, string> = {
  idle: 'IDLE',
  connecting: 'CONNECTING',
  running: 'RUNNING',
  finished: 'FINISHED',
  stopped: 'STOPPED',
  error: 'ERROR',
};

function statusColor(status: ExplorationStatus): string {
  if (status === 'running') return UI.exploreAccent;
  if (status === 'error') return UI.danger;
  if (status === 'connecting') return UI.mock;
  return '#cbd5e1';
}

export default function MissionScreen() {
  const router = useRouter();
  const { mode, targetPhoto } = useMission();
  const { snapshot, status, statusMessage } = useExplorationStream();
  const [pendingAction, setPendingAction] = useState<'start' | 'stop' | null>(null);
  const [layer, setLayer] = useState<MapLayer>('live');

  const active = ACTIVE_STATUSES.includes(status);
  const startDisabled = active || pendingAction !== null;
  const stopDisabled = !active || pendingAction !== null;
  const isFind = mode === 'find-object';
  const layerTick = usePolling(active && layer !== 'live', LAYER_REFRESH_MS);

  async function handleStart() {
    setPendingAction('start');
    try {
      // "Znajdź obiekt" = cel wybierany z mapy przeszukania (belief), eksploracja = frontiery.
      await startExploration(isFind ? 'belief' : 'frontier');
    } catch (error) {
      Alert.alert('Start', error instanceof Error ? error.message : 'Nie udało się wystartować misji');
    } finally {
      setPendingAction(null);
    }
  }

  async function handleStop() {
    setPendingAction('stop');
    try {
      await stopExploration();
    } catch (error) {
      Alert.alert('Stop', error instanceof Error ? error.message : 'Nie udało się zatrzymać misji');
    } finally {
      setPendingAction(null);
    }
  }

  function goToMenu() {
    // Wejście wprost na /mission (odświeżenie strony, wklejony link) nie zostawia
    // historii nawigacji, więc router.back() byłby pustą operacją i przycisk
    // wyglądałby na zepsuty. W takim razie wracamy do menu jawnie.
    if (router.canGoBack()) {
      router.back();
    } else {
      router.replace('/');
    }
  }

  async function handleBack() {
    if (!active) {
      goToMenu();
      return;
    }
    const confirmed = await confirmAction(
      'Misja w toku',
      'Zatrzymać robota i wrócić do wyboru trybu?',
      'Zatrzymaj i wróć',
      'Zostań'
    );
    if (!confirmed) {
      return;
    }
    try {
      await stopExploration();
    } catch {
      // Wracamy mimo błędu — aktualny stan i tak przyjdzie strumieniem.
    }
    goToMenu();
  }

  function openDiagnostics() {
    Alert.alert('Diagnostyka', `API: ${API_BASE_URL}\nWS: ${EXPLORATION_STREAM_URL}`, [
      {
        text: 'Ping backendu',
        onPress: async () => {
          try {
            Alert.alert('Backend', await pingBackend());
          } catch (error) {
            Alert.alert('Backend', error instanceof Error ? error.message : 'Brak połączenia');
          }
        },
      },
      {
        text: 'Hello Spot',
        onPress: async () => {
          try {
            Alert.alert('Hello Spot', await runHelloSpot());
          } catch (error) {
            Alert.alert('Hello Spot', error instanceof Error ? error.message : 'Nie powiodło się');
          }
        },
      },
      { text: 'Anuluj', style: 'cancel' },
    ]);
  }

  const chipStyle = isFind
    ? { backgroundColor: UI.findBg, borderColor: UI.findBorder }
    : { backgroundColor: UI.exploreBg, borderColor: UI.exploreBorder };
  const chipTextColor = isFind ? UI.findText : UI.exploreText;
  const chipAccent = isFind ? UI.findAccent : UI.exploreAccent;

  return (
    <SafeAreaView style={styles.safeArea} edges={['top', 'bottom']}>
      <View style={styles.header}>
        <Pressable onPress={handleBack} style={styles.backButton} accessibilityLabel="Wróć do wyboru trybu">
          <Text style={styles.backGlyph}>‹</Text>
        </Pressable>
        <View style={[styles.chip, chipStyle]}>
          <View style={[styles.dot, { backgroundColor: active ? chipAccent : UI.textFaint }]} />
          <Text style={[styles.chipText, { color: chipTextColor }]}>{MISSION_MODE_LABELS[mode]}</Text>
          <View style={styles.spacer} />
          <Text style={[styles.mono, { color: chipAccent }]}>{active ? 'w toku' : 'bezczynny'}</Text>
        </View>
        <Pressable onPress={openDiagnostics} style={styles.iconButton} accessibilityLabel="Diagnostyka">
          <Text style={styles.iconButtonText}>•••</Text>
        </Pressable>
      </View>

      <MapLayerTabs value={layer} onChange={setLayer} />

      <View style={styles.mapArea}>
        {layer === 'live' ? (
          <ExplorationMap snapshot={snapshot} />
        ) : (
          <BackendImage
            uri={`${API_BASE_URL}/exploration/map.png?layer=${layer}&t=${layerTick}`}
            placeholder="brak danych tej warstwy"
            style={styles.layerImage}
          />
        )}
        {isFind && targetPhoto !== null ? (
          <View style={styles.targetThumb}>
            <Image source={{ uri: targetPhoto.uri }} style={styles.targetImage} resizeMode="cover" />
            <Text style={styles.targetLabel}>CEL</Text>
          </View>
        ) : null}
      </View>

      <View style={styles.telemetry}>
        <Text style={[styles.mono, styles.telemetryLabel]}>STATUS</Text>
        <Text style={[styles.mono, { color: statusColor(status) }]}>{STATUS_TEXT[status]}</Text>
        <View style={styles.spacer} />
        <Text style={[styles.mono, { color: UI.textMuted }]}>iter {statusMessage.iteration}</Text>
        {snapshot?.robot ? (
          <>
            <Text style={[styles.mono, { color: '#475569' }]}>·</Text>
            <Text style={[styles.mono, { color: UI.textMuted }]}>
              x {snapshot.robot.x.toFixed(1)} y {snapshot.robot.y.toFixed(1)}
            </Text>
          </>
        ) : null}
      </View>

      {statusMessage.blind_cameras && statusMessage.blind_cameras.length > 0 ? (
        <View style={styles.degradedBar}>
          <Text style={styles.degradedText}>
            TRYB AWARYJNY — uszkodzone kamery: {statusMessage.blind_cameras.join(', ')}. Robot nie
            idzie w ich stronę, najpierw się obraca.
          </Text>
        </View>
      ) : null}

      {statusMessage.error ? (
        <View style={styles.errorBar}>
          <Text style={styles.errorText}>{statusMessage.error}</Text>
        </View>
      ) : null}

      {isFind ? (
        <View style={styles.findNote}>
          <Text style={styles.findNoteText}>{searchNote(snapshot?.search, statusMessage)}</Text>
        </View>
      ) : null}

      <CameraStrip active={active} />

      <View style={styles.buttons}>
        <Pressable
          disabled={startDisabled}
          onPress={handleStart}
          style={[styles.button, styles.startButton, startDisabled && styles.disabledButton]}>
          <Text style={styles.buttonText}>Start</Text>
        </Pressable>
        <Pressable
          disabled={stopDisabled}
          onPress={handleStop}
          style={[styles.button, styles.stopButton, stopDisabled && styles.disabledButton]}>
          <Text style={styles.buttonText}>Stop</Text>
        </Pressable>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  backButton: {
    alignItems: 'center',
    height: 44,
    justifyContent: 'center',
    marginLeft: -8,
    width: 44,
  },
  backGlyph: {
    color: '#cbd5e1',
    fontSize: 30,
    lineHeight: 34,
  },
  button: {
    alignItems: 'center',
    flexBasis: 0,
    flexGrow: 1,
    justifyContent: 'center',
    minHeight: 64,
  },
  buttonText: {
    color: '#ffffff',
    fontSize: 20,
    fontWeight: '700',
  },
  buttons: {
    flexDirection: 'row',
    width: '100%',
  },
  chip: {
    alignItems: 'center',
    borderRadius: 20,
    borderWidth: 1,
    flexDirection: 'row',
    flexGrow: 1,
    gap: 8,
    paddingHorizontal: 13,
    paddingVertical: 7,
  },
  chipText: {
    fontSize: 13.5,
    fontWeight: '600',
  },
  degradedBar: {
    backgroundColor: '#2a1f0b',
    borderColor: UI.mock,
    borderRadius: 10,
    borderWidth: 1,
    marginBottom: 10,
    marginHorizontal: 16,
    padding: 11,
  },
  degradedText: {
    color: UI.mock,
    fontSize: 12.5,
    lineHeight: 18,
  },
  disabledButton: {
    opacity: 0.45,
  },
  dot: {
    borderRadius: 4,
    height: 7,
    width: 7,
  },
  errorBar: {
    backgroundColor: UI.dangerBg,
    borderColor: UI.dangerBorder,
    borderRadius: 10,
    borderWidth: 1,
    marginBottom: 10,
    marginHorizontal: 16,
    padding: 11,
  },
  errorText: {
    color: UI.danger,
    fontSize: 12.5,
    lineHeight: 18,
  },
  findNote: {
    backgroundColor: UI.findPanelBg,
    borderColor: UI.findBg,
    borderRadius: 10,
    borderWidth: 1,
    marginBottom: 12,
    marginHorizontal: 16,
    padding: 11,
  },
  findNoteText: {
    color: UI.findBody,
    fontSize: 11.5,
    lineHeight: 17,
  },
  header: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 10,
    paddingBottom: 14,
    paddingHorizontal: 16,
    paddingTop: 10,
  },
  iconButton: {
    alignItems: 'center',
    backgroundColor: UI.surface,
    borderColor: UI.border,
    borderRadius: 20,
    borderWidth: 1,
    height: 40,
    justifyContent: 'center',
    width: 40,
  },
  iconButtonText: {
    color: '#cbd5e1',
    fontSize: 14,
    fontWeight: '800',
  },
  layerImage: {
    backgroundColor: UI.background,
    height: '100%',
    width: '100%',
  },
  mapArea: {
    alignItems: 'center',
    backgroundColor: UI.background,
    flexGrow: 1,
    flexShrink: 1,
    justifyContent: 'center',
    paddingHorizontal: 12,
    width: '100%',
  },
  mono: {
    fontFamily: MONO,
    fontSize: 12.5,
  },
  safeArea: {
    backgroundColor: UI.background,
    flex: 1,
  },
  spacer: {
    flexGrow: 1,
  },
  startButton: {
    backgroundColor: UI.start,
  },
  stopButton: {
    backgroundColor: UI.stop,
  },
  targetImage: {
    height: 70,
    width: '100%',
  },
  targetLabel: {
    color: UI.findText,
    fontFamily: MONO,
    fontSize: 9.5,
    letterSpacing: 1,
    paddingVertical: 4,
    textAlign: 'center',
  },
  targetThumb: {
    backgroundColor: UI.background,
    borderColor: UI.findAccent,
    borderRadius: 12,
    borderWidth: 2,
    overflow: 'hidden',
    position: 'absolute',
    right: 20,
    top: 12,
    width: 92,
  },
  telemetry: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 10,
    paddingHorizontal: 16,
    paddingVertical: 12,
  },
  telemetryLabel: {
    color: UI.textFaint,
    fontSize: 11.5,
    letterSpacing: 1.2,
  },
});
