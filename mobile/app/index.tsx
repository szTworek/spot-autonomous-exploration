import { useState } from 'react';
import { Alert, Pressable, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { ExplorationMap } from '@/components/exploration-map';
import { API_BASE_URL, EXPLORATION_STREAM_URL } from '@/constants/api';
import { useExplorationStream } from '@/hooks/use-exploration-stream';
import { pingBackend, runHelloSpot } from '@/services/diagnostics-api';
import { startExploration, stopExploration } from '@/services/exploration-api';
import type { ExplorationStatus } from '@/types/exploration';

const ACTIVE_STATUSES: ExplorationStatus[] = ['connecting', 'running'];

function isActive(status: ExplorationStatus): boolean {
  return ACTIVE_STATUSES.includes(status);
}

export default function HomeScreen() {
  const { snapshot, status } = useExplorationStream();
  const [pendingAction, setPendingAction] = useState<'start' | 'stop' | null>(null);
  const active = isActive(status);
  const startDisabled = active || pendingAction !== null;
  const stopDisabled = !active || pendingAction !== null;

  async function handleStart() {
    setPendingAction('start');
    try {
      await startExploration();
    } catch (error) {
      Alert.alert('Start', error instanceof Error ? error.message : 'Nie udało się wystartować eksploracji');
    } finally {
      setPendingAction(null);
    }
  }

  async function handleStop() {
    setPendingAction('stop');
    try {
      await stopExploration();
    } catch (error) {
      Alert.alert('Stop', error instanceof Error ? error.message : 'Nie udało się zatrzymać eksploracji');
    } finally {
      setPendingAction(null);
    }
  }

  async function handlePingBackend() {
    try {
      const message = await pingBackend();
      Alert.alert('Backend', message);
    } catch (error) {
      Alert.alert('Backend', error instanceof Error ? error.message : 'Brak połączenia z backendem');
    }
  }

  async function handleHelloSpot() {
    try {
      const message = await runHelloSpot();
      Alert.alert('Hello Spot', message);
    } catch (error) {
      Alert.alert('Hello Spot', error instanceof Error ? error.message : 'Nie udało się uruchomić Hello Spot');
    }
  }

  function openDiagnostics() {
    Alert.alert('Diagnostyka', `API: ${API_BASE_URL}\nWS: ${EXPLORATION_STREAM_URL}`, [
      { text: 'Ping backendu', onPress: handlePingBackend },
      { text: 'Hello Spot', onPress: handleHelloSpot },
      { text: 'Anuluj', style: 'cancel' },
    ]);
  }

  return (
    <SafeAreaView style={styles.safeArea}>
      <Pressable onPress={openDiagnostics} style={styles.diagnosticsButton}>
        <Text style={styles.diagnosticsButtonText}>•••</Text>
      </Pressable>
      <View style={styles.mapArea}>
        <ExplorationMap snapshot={snapshot} />
      </View>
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
  button: {
    alignItems: 'center',
    flex: 1,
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
  disabledButton: {
    opacity: 0.45,
  },
  diagnosticsButton: {
    alignItems: 'center',
    backgroundColor: 'rgba(17, 24, 39, 0.82)',
    borderColor: 'rgba(255, 255, 255, 0.25)',
    borderRadius: 18,
    borderWidth: 1,
    height: 36,
    justifyContent: 'center',
    position: 'absolute',
    right: 12,
    top: 12,
    width: 36,
    zIndex: 10,
  },
  diagnosticsButtonText: {
    color: '#ffffff',
    fontSize: 14,
    fontWeight: '800',
    letterSpacing: -1,
  },
  mapArea: {
    alignItems: 'center',
    backgroundColor: '#111827',
    flex: 1,
    justifyContent: 'center',
    padding: 12,
    width: '100%',
  },
  safeArea: {
    backgroundColor: '#111827',
    flex: 1,
  },
  startButton: {
    backgroundColor: '#16a34a',
  },
  stopButton: {
    backgroundColor: '#dc2626',
  },
});
