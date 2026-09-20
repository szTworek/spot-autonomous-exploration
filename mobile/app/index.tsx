import { useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Alert, Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { API_BASE_URL, EXPLORATION_STREAM_URL } from '@/constants/api';
import { MONO, UI } from '@/constants/ui';
import { useExplorationStream } from '@/hooks/use-exploration-stream';
import { useMission } from '@/hooks/use-mission';
import { pingBackend, runHelloSpot } from '@/services/diagnostics-api';

const STATUS_LABELS: Record<string, string> = {
  idle: 'gotowy',
  connecting: 'łączenie…',
  running: 'misja w toku',
  finished: 'misja zakończona',
  stopped: 'misja zatrzymana',
  error: 'błąd',
};

export default function MenuScreen() {
  const router = useRouter();
  const { selectMode } = useMission();
  const { connected, statusMessage } = useExplorationStream();
  const [lastIteration, setLastIteration] = useState(0);

  // Zapamiętaj ostatnią niezerową iterację, by po zakończeniu misji pokazać jej rozmiar.
  useEffect(() => {
    if (statusMessage.iteration > 0) {
      setLastIteration(statusMessage.iteration);
    }
  }, [statusMessage.iteration]);

  const openDiagnostics = useCallback(() => {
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
  }, []);

  function startExploreMission() {
    selectMode('explore');
    router.push('/mission');
  }

  function startFindObjectMission() {
    selectMode('find-object');
    router.push('/find-object');
  }

  const isMock = statusMessage.mode === 'mock';

  return (
    <SafeAreaView style={styles.safeArea} edges={['top', 'bottom']}>
      <View style={styles.header}>
        <View style={styles.headerText}>
          <Text style={styles.eyebrow}>BOSTON DYNAMICS SPOT</Text>
          <Text style={styles.title}>Wybierz tryb misji</Text>
        </View>
        <Pressable onPress={openDiagnostics} style={styles.iconButton} accessibilityLabel="Diagnostyka">
          <Text style={styles.iconButtonText}>•••</Text>
        </Pressable>
      </View>

      <View style={styles.connectionRow}>
        <View
          style={[
            styles.dot,
            { backgroundColor: isMock ? UI.mock : connected ? UI.exploreAccent : UI.stop },
          ]}
        />
        {isMock ? <Text style={[styles.mono, { color: UI.mock }]}>TRYB MOCK</Text> : null}
        {isMock ? <Text style={[styles.mono, { color: UI.textFaint }]}>·</Text> : null}
        <Text style={[styles.mono, { color: UI.textMuted }]}>
          {connected ? 'backend połączony' : 'brak połączenia z backendem'}
        </Text>
      </View>

      <View style={styles.cards}>
        <Pressable
          onPress={startExploreMission}
          style={({ pressed }) => [styles.card, pressed && styles.cardPressed]}
          accessibilityRole="button">
          <View style={styles.cardHead}>
            <View style={[styles.cardIcon, { backgroundColor: UI.exploreBg }]}>
              <Text style={[styles.cardIconGlyph, { color: UI.exploreAccent }]}>⬡</Text>
            </View>
            <Text style={styles.cardTitle}>Eksploracja terenu</Text>
            <Text style={styles.chevron}>›</Text>
          </View>
          <Text style={styles.cardBody}>
            Spot samodzielnie mapuje otoczenie, dobierając kolejne granice nieznanego obszaru.
          </Text>
          <Text style={[styles.cardMeta, { color: UI.exploreAccent }]}>gotowe do startu</Text>
        </Pressable>

        <Pressable
          onPress={startFindObjectMission}
          style={({ pressed }) => [styles.card, styles.cardFind, pressed && styles.cardPressed]}
          accessibilityRole="button">
          <View style={styles.cardHead}>
            <View style={[styles.cardIcon, { backgroundColor: UI.findBg }]}>
              <Text style={[styles.cardIconGlyph, { color: UI.findAccent }]}>◎</Text>
            </View>
            <Text style={styles.cardTitle}>Znajdź obiekt</Text>
            <Text style={styles.chevron}>›</Text>
          </View>
          <Text style={styles.cardBody}>
            Ta sama eksploracja, ale Spot porównuje otoczenie ze wskazanym przedmiotem.
          </Text>
          <Text style={[styles.cardMeta, { color: UI.findAccent }]}>wymaga zdjęcia celu</Text>
        </Pressable>
      </View>

      <View style={styles.footer}>
        <View style={styles.divider} />
        <View style={styles.footerRow}>
          <Text style={[styles.mono, styles.footerLabel]}>OSTATNIA MISJA</Text>
          <View style={styles.spacer} />
          <Text style={[styles.mono, { color: UI.text }]}>{lastIteration} iter.</Text>
          <Text style={[styles.mono, { color: UI.textFaint }]}>·</Text>
          <Text style={[styles.mono, { color: UI.textMuted }]}>
            {STATUS_LABELS[statusMessage.status] ?? statusMessage.status}
          </Text>
        </View>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  cardBody: {
    color: UI.textMuted,
    fontSize: 14,
    lineHeight: 21,
  },
  cardFind: {
    borderColor: '#4a2b58',
  },
  cardHead: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 14,
  },
  cardIcon: {
    alignItems: 'center',
    borderRadius: 13,
    height: 46,
    justifyContent: 'center',
    width: 46,
  },
  cardIconGlyph: {
    fontSize: 22,
  },
  cardMeta: {
    fontFamily: MONO,
    fontSize: 12,
  },
  cardPressed: {
    opacity: 0.7,
  },
  cardTitle: {
    color: UI.text,
    flexGrow: 1,
    fontSize: 19,
    fontWeight: '600',
  },
  cards: {
    flexGrow: 1,
    gap: 14,
    paddingHorizontal: 20,
    paddingTop: 22,
  },
  card: {
    backgroundColor: UI.surface,
    borderColor: UI.border,
    borderRadius: 16,
    borderWidth: 1,
    gap: 14,
    padding: 20,
  },
  chevron: {
    color: UI.textFaint,
    fontSize: 22,
  },
  connectionRow: {
    alignItems: 'center',
    flexDirection: 'row',
    gap: 8,
    paddingHorizontal: 20,
  },
  divider: {
    backgroundColor: UI.divider,
    height: 1,
  },
  dot: {
    borderRadius: 4,
    height: 7,
    width: 7,
  },
  eyebrow: {
    color: UI.textMuted,
    fontFamily: MONO,
    fontSize: 11,
    letterSpacing: 1.4,
  },
  footer: {
    gap: 9,
    padding: 20,
  },
  footerLabel: {
    color: UI.textFaint,
    letterSpacing: 1.2,
  },
  footerRow: {
    alignItems: 'baseline',
    flexDirection: 'row',
    gap: 8,
  },
  header: {
    alignItems: 'flex-start',
    flexDirection: 'row',
    gap: 12,
    paddingBottom: 18,
    paddingHorizontal: 20,
    paddingTop: 12,
  },
  headerText: {
    flexGrow: 1,
    gap: 6,
  },
  iconButton: {
    alignItems: 'center',
    backgroundColor: UI.surface,
    borderColor: UI.border,
    borderRadius: 22,
    borderWidth: 1,
    height: 44,
    justifyContent: 'center',
    width: 44,
  },
  iconButtonText: {
    color: '#cbd5e1',
    fontSize: 15,
    fontWeight: '800',
  },
  mono: {
    fontFamily: MONO,
    fontSize: 12,
  },
  safeArea: {
    backgroundColor: UI.background,
    flex: 1,
  },
  spacer: {
    flexGrow: 1,
  },
  title: {
    color: UI.text,
    fontSize: 26,
    fontWeight: '600',
  },
});
