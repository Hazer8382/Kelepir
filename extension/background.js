/**
 * MV3 service worker of "Kelepir'e gönder". All logic lives in lib/; listeners are registered
 * synchronously here so Chrome can wake the worker for the popup's messages.
 */
import { startWorker } from './lib/worker.js';

startWorker(chrome);
