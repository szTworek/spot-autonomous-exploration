import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

const API_URL = process.env.API_URL;

type BackendResponse = {
  message: string;
};

export default function HomeScreen() {
  const [message, setMessage] = useState('Łączenie z backendem...');

  useEffect(() => {
    async function loadMessage() {
      try {
        if (!API_URL) {
          throw new Error('Missing API URL');
        }

        const response = await fetch(API_URL);

        if (!response.ok) {
          throw new Error('Backend response error');
        }

        const data = (await response.json()) as BackendResponse;
        setMessage(data.message);
      } catch {
        setMessage('Brak połączenia z backendem');
      }
    }

    void loadMessage();
  }, []);

  return (
    <View style={styles.container}>
      <Text style={styles.message}>{message}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    alignItems: 'center',
    backgroundColor: '#ffffff',
    flex: 1,
    justifyContent: 'center',
    padding: 24,
  },
  message: {
    color: '#000000',
    fontSize: 24,
    textAlign: 'center',
  },
});
