import { DarkTheme, DefaultTheme, ThemeProvider } from '@react-navigation/native';
import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import 'react-native-reanimated';

import { MissionProvider } from '@/hooks/use-mission';
import { useColorScheme } from '@/hooks/use-color-scheme';

export default function RootLayout() {
  const colorScheme = useColorScheme();

  return (
    <ThemeProvider value={colorScheme === 'dark' ? DarkTheme : DefaultTheme}>
      <MissionProvider>
        <Stack screenOptions={{ headerShown: false, contentStyle: { backgroundColor: '#111827' } }}>
          <Stack.Screen name="index" />
          <Stack.Screen name="find-object" />
          <Stack.Screen name="mission" />
        </Stack>
      </MissionProvider>
      <StatusBar style="light" />
    </ThemeProvider>
  );
}
