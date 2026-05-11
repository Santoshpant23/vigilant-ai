import { describe, it, expect } from 'vitest';
import { ev, api, type EventData } from '../api';

function makeEvent(overrides: Partial<EventData> = {}): EventData {
  return {
    clip_id: 'c00_w0001',
    video_source: 'test.mp4',
    start: 0,
    end: 10,
    duration: 10,
    detections: {
      people_count: 2,
      vehicle_count: 0,
      peak_motion: 0.4,
      mean_motion: 0.2,
      contact_score: 0.1,
      objects: null,
    },
    event: { label: 'walking', confidence: 0.7 },
    caption: 'two people walking',
    tags: ['routine'],
    alert: { score: 0.2, stage: 'none', reason: '' },
    ...overrides,
  } as EventData;
}

describe('ev() helper', () => {
  it('flattens nested fields with sensible defaults', () => {
    const flat = ev(makeEvent());
    expect(flat.clipId).toBe('c00_w0001');
    expect(flat.people).toBe(2);
    expect(flat.label).toBe('walking');
    expect(flat.alertScore).toBe(0.2);
    expect(flat.alertStage).toBe('none');
  });

  it('defaults to 0 when nested numeric fields are missing', () => {
    // Force the optional-chaining defaults to fire
    const e = makeEvent();
    // @ts-expect-error testing the optional-chaining defaults
    e.detections = undefined;
    // @ts-expect-error testing the optional-chaining defaults
    e.event = undefined;
    // @ts-expect-error testing the optional-chaining defaults
    e.alert = undefined;
    const flat = ev(e);
    expect(flat.people).toBe(0);
    expect(flat.vehicles).toBe(0);
    expect(flat.confidence).toBe(0);
    expect(flat.alertScore).toBe(0);
    expect(flat.alertStage).toBe('none');
    expect(flat.label).toBe('activity');
  });

  it('falls back to non-array tags as []', () => {
    const e = makeEvent();
    // @ts-expect-error exercising the Array.isArray guard with a non-array
    e.tags = 'not-an-array';
    expect(ev(e).tags).toEqual([]);
  });

  it('computes duration from end-start when explicit field is missing', () => {
    const e = makeEvent({ start: 5, end: 17 });
    // @ts-expect-error testing fallback when duration is missing
    delete e.duration;
    expect(ev(e).duration).toBe(12);
  });

  it('preserves optional similarity + search method', () => {
    const e = makeEvent();
    e.similarity = 0.84;
    e.search_method = 'semantic';
    const flat = ev(e);
    expect(flat.similarity).toBe(0.84);
    expect(flat.searchMethod).toBe('semantic');
  });
});

describe('csv download URLs', () => {
  it('builds events CSV URL', () => {
    expect(api.csvEventsUrl('demo_mp4')).toMatch(/\/videos\/demo_mp4\/events\.csv$/);
  });

  it('builds alerts CSV URL', () => {
    expect(api.csvAlertsUrl('demo_mp4')).toMatch(/\/videos\/demo_mp4\/alerts\.csv$/);
  });

  it('url-encodes weird video ids', () => {
    // A real video_id should never have a slash, but encode defensively anyway.
    const url = api.csvEventsUrl('weird/id with space');
    expect(url).not.toContain('weird/id');
    expect(url).toContain('weird%2Fid');
  });
});
