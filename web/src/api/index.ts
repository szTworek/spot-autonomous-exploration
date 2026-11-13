import { HttpApi } from './http';
import { MockApi } from './mock';
import type { Api } from './types';

/** Tryb wybiera komenda uruchomienia: `npm run mock` albo `npm run prod`. */
export const IS_MOCK = import.meta.env.MODE === 'mock';

export const api: Api = IS_MOCK ? new MockApi() : new HttpApi();
