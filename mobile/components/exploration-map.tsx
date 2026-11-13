import { memo, useMemo } from 'react';
import { StyleSheet, View } from 'react-native';
import Svg, { Circle, Image as SvgImage, Polyline } from 'react-native-svg';

import { decodeSnapshotMap, pointsToSvg, worldToPixel } from '@/lib/decode-snapshot';
import type { Point, SnapshotMessage } from '@/types/exploration';

type ExplorationMapProps = {
  snapshot: SnapshotMessage | null;
};

function robotPoint(snapshot: SnapshotMessage): Point | null {
  if (!snapshot.robot) {
    return null;
  }
  return [snapshot.robot.x, snapshot.robot.y];
}

export const ExplorationMap = memo(function ExplorationMap({ snapshot }: ExplorationMapProps) {
  const mapImage = useMemo(() => {
    if (!snapshot) {
      return null;
    }

    try {
      return decodeSnapshotMap(snapshot);
    } catch {
      return null;
    }
  }, [snapshot]);

  if (!snapshot || !mapImage || !mapImage.extent) {
    return <View style={styles.placeholder} />;
  }

  const { cols, dataUri, extent, rows } = mapImage;
  const pathPoints = pointsToSvg(snapshot.path, extent, rows, cols);
  const trajectoryPoints = pointsToSvg(snapshot.trajectory, extent, rows, cols);
  const robot = robotPoint(snapshot);
  const robotPixel = robot ? worldToPixel(robot, extent, rows, cols) : null;
  const goalPixel = snapshot.goal ? worldToPixel(snapshot.goal, extent, rows, cols) : null;
  const markerRadius = Math.max(4, Math.min(rows, cols) * 0.015);
  const strokeWidth = Math.max(2, Math.min(rows, cols) * 0.006);

  return (
    <View style={styles.container}>
      <Svg height="100%" viewBox={`0 0 ${cols} ${rows}`} width="100%">
        <SvgImage height={rows} href={dataUri} preserveAspectRatio="none" width={cols} x={0} y={0} />
        {trajectoryPoints ? (
          <Polyline
            fill="none"
            points={trajectoryPoints}
            stroke="#06b6d4"
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={strokeWidth}
          />
        ) : null}
        {pathPoints ? (
          <Polyline
            fill="none"
            points={pathPoints}
            stroke="#ef4444"
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={strokeWidth * 1.35}
          />
        ) : null}
        {goalPixel ? (
          <Circle
            cx={goalPixel.x}
            cy={goalPixel.y}
            fill="#fde047"
            r={markerRadius}
            stroke="#111827"
            strokeWidth={strokeWidth}
          />
        ) : null}
        {robotPixel ? (
          <Circle
            cx={robotPixel.x}
            cy={robotPixel.y}
            fill="#d946ef"
            r={markerRadius * 1.2}
            stroke="#111827"
            strokeWidth={strokeWidth}
          />
        ) : null}
      </Svg>
    </View>
  );
});

const styles = StyleSheet.create({
  // Mapa wypełnia dostępny obszar, a SVG sam dopasowuje się do niego z zachowaniem proporcji.
  // Sztywny kwadrat (aspectRatio) na szerokim ekranie wychodził poza obszar i zasłaniał zakładki warstw.
  container: {
    borderRadius: 8,
    flex: 1,
    overflow: 'hidden',
    width: '100%',
  },
  placeholder: {
    backgroundColor: '#3f3f46',
    borderRadius: 8,
    flex: 1,
    width: '100%',
  },
});
