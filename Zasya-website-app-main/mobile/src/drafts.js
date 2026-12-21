// Report drafts: a photo and its location saved on the spot ("Finish later") and sent from home.
// Only on this phone: the photo is a file in the app's own documents folder (never the camera roll,
// never uploaded until it is sent), the rest a list in AsyncStorage. A draft keeps the time and the
// place of its photo; the server takes a report from a draft for DRAFT_MAX_DAYS (server.py), so
// older drafts are deleted here, and at most MAX_DRAFTS are kept.
import AsyncStorage from '@react-native-async-storage/async-storage';
import { Directory, File, Paths } from 'expo-file-system';
import { useEffect, useState } from 'react';

export const MAX_DRAFTS = 10;
export const DRAFT_MAX_DAYS = 7;
const KEY = 'zasya_drafts';
const DAY_MS = 24 * 60 * 60 * 1000;

let drafts = null;        // the list, once read: [{ id, file, lat, lng, accuracy, takenAt, tags, description, issueId }]
const listeners = new Set();

function folder() {
  const dir = new Directory(Paths.document, 'drafts');
  if (!dir.exists) dir.create();
  return dir;
}

function notify() {
  for (const fn of listeners) fn(drafts);
}

async function save() {
  await AsyncStorage.setItem(KEY, JSON.stringify(drafts));
  notify();
}

const expired = (d) => !(Date.parse(d.takenAt) > Date.now() - DRAFT_MAX_DAYS * DAY_MS);

function removeFile(d) {
  try {
    const f = new File(d.file);
    if (f.exists) f.delete();
  } catch { /* already gone */ }
}

// The drafts, newest first. Expired ones (and ones whose photo file is gone) are deleted on the way.
export async function loadDrafts() {
  if (drafts) return drafts;
  let list = [];
  try {
    const raw = JSON.parse((await AsyncStorage.getItem(KEY)) || '[]');
    if (Array.isArray(raw)) list = raw.filter((d) => d && typeof d.id === 'string' && typeof d.file === 'string');
  } catch { /* unreadable: start over */ }
  const keep = [];
  for (const d of list) {
    let gone = true;
    try { gone = !new File(d.file).exists; } catch { /* treated as gone */ }
    if (expired(d) || gone) removeFile(d);
    else keep.push(d);
  }
  drafts = keep.sort((a, b) => Date.parse(b.takenAt) - Date.parse(a.takenAt));
  if (keep.length !== list.length) await save().catch(() => {});
  notify();
  return drafts;
}

// Save a draft: `base64` is the photo as it would be uploaded (already shrunk, see photo.js).
// Throws Error('drafts_full') at MAX_DRAFTS.
export async function saveDraft({ base64, lat, lng, accuracy, takenAt, tags = [], description = '', issueId = null }) {
  await loadDrafts();
  if (drafts.length >= MAX_DRAFTS) throw Object.assign(new Error('drafts_full'), { code: 'drafts_full' });
  const id = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  const file = new File(folder(), `${id}.jpg`);
  file.write(base64, { encoding: 'base64' });
  const draft = {
    id, file: file.uri, lat, lng, accuracy: accuracy ?? null, takenAt: takenAt || new Date().toISOString(),
    tags, description, issueId,
  };
  drafts = [draft, ...drafts];
  try {
    await save();
  } catch (e) {
    drafts = drafts.filter((d) => d.id !== id);
    removeFile(draft);
    throw e;
  }
  return draft;
}

export async function deleteDraft(id) {
  await loadDrafts();
  const d = drafts.find((x) => x.id === id);
  if (!d) return;
  removeFile(d);
  drafts = drafts.filter((x) => x.id !== id);
  await save().catch(() => {});
}

// The draft's photo as base64, for sending.
export async function draftPhoto(draft) {
  return new File(draft.file).base64();
}

export const draftDaysLeft = (d) => Math.max(0, Math.ceil((Date.parse(d.takenAt) + DRAFT_MAX_DAYS * DAY_MS - Date.now()) / DAY_MS));

// The drafts, kept up to date.
export function useDrafts() {
  const [list, setList] = useState(drafts || []);
  useEffect(() => {
    listeners.add(setList);
    loadDrafts().then(setList).catch(() => {});
    return () => { listeners.delete(setList); };
  }, []);
  return list;
}

// November to March: the hint says it's for the cold.
export const coldMonths = () => [10, 11, 0, 1, 2].includes(new Date().getMonth());
