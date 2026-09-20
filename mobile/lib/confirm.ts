import { Alert, Platform } from 'react-native';

/**
 * Potwierdzenie tak/nie działające na obu platformach.
 *
 * react-native-web nie implementuje Alert.alert (to pusta funkcja), więc na webie
 * dialog nigdy by się nie pokazał, a przycisk wyglądałby na zepsuty. Tam używamy
 * window.confirm; na urządzeniu zostaje natywny Alert.
 */
export function confirmAction(
  title: string,
  message: string,
  confirmLabel: string,
  cancelLabel = 'Anuluj'
): Promise<boolean> {
  if (Platform.OS === 'web') {
    if (typeof window === 'undefined' || typeof window.confirm !== 'function') {
      return Promise.resolve(true);
    }
    return Promise.resolve(window.confirm(`${title}\n\n${message}`));
  }

  return new Promise((resolve) => {
    Alert.alert(title, message, [
      { text: cancelLabel, style: 'cancel', onPress: () => resolve(false) },
      { text: confirmLabel, style: 'destructive', onPress: () => resolve(true) },
    ]);
  });
}
