export type ExplorationStatus =
  | 'idle'
  | 'connecting'
  | 'running'
  | 'finished'
  | 'stopped'
  | 'error';

export type Point = [number, number];

export type GridPayload = {
  rows: number;
  cols: number;
  dtype: 'uint8';
  encoding: 'zlib+base64';
  data: string;
};

export type RobotPose = {
  x: number;
  y: number;
  yaw: number;
};

export type BackendMode = 'real' | 'mock';

export type StatusMessage = {
  type: 'status';
  status: ExplorationStatus;
  running: boolean;
  iteration: number;
  error: string | null;
  /** Tryb backendu: 'mock' = odtwarzanie nagrania, bez Spota. */
  mode?: BackendMode;
};

export type SnapshotMessage = {
  type: 'snapshot';
  iteration: number;
  status: ExplorationStatus;
  resolution: number;
  half_extent: number;
  origin_xy: Point | null;
  extent: [number, number, number, number] | null;
  robot: RobotPose | null;
  trajectory: Point[];
  path: Point[];
  goal: Point | null;
  path_inflation_cells: number;
  grid: GridPayload | null;
  message: string | null;
};

export type StreamMessage = StatusMessage | SnapshotMessage;
