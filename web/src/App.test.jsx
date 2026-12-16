import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from './App';

function mockFetchResponse(data, ok = true, status = 200) {
  return Promise.resolve({
    ok,
    status,
    text: () => Promise.resolve(JSON.stringify(data)),
    json: () => Promise.resolve(data),
  });
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  Object.defineProperty(document, 'hidden', { configurable: true, value: false });
});

describe('App', () => {
  it('renders the empty state when the API returns no events', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => mockFetchResponse([]));

    render(<App />);

    expect(screen.getByText('Loading...')).toBeInTheDocument();
    expect(await screen.findByText('Everything is probably alright')).toBeInTheDocument();
    expect(document.body.style.backgroundColor).toBe('rgb(134, 194, 50)');
    expect(fetchSpy).toHaveBeenCalledWith('/api/events', expect.objectContaining({ signal: expect.any(AbortSignal) }));
  });

  it('renders events, sets severity background, and toggles logs without crashing on missing logs', async () => {
    const events = [
      {
        cluster: 'p-aks',
        alertname: 'PodCrashLooping',
        namespace: 'prod',
        message: 'Pod restarted',
        severity: 'critical',
        triggered: 'Mon, 01 12:00',
        logs: ['error line 1'],
      },
      {
        cluster: 'd-aks',
        alertname: 'NoLogsAlert',
        namespace: 'dev',
        message: 'Missing logs field',
        severity: 'warning',
        triggered: 'Mon, 01 12:00',
      },
    ];
    vi.spyOn(globalThis, 'fetch').mockImplementation(() => mockFetchResponse(events));

    render(<App />);

    expect(await screen.findByText('PodCrashLooping')).toBeInTheDocument();
    expect(document.body.style.backgroundColor).toBe('rgb(252, 68, 69)');

    fireEvent.click(screen.getByText('PodCrashLooping'));
    expect(screen.getByText('error line 1')).toBeInTheDocument();

    fireEvent.click(screen.getByText('NoLogsAlert'));
    expect(screen.getByText('NoLogsAlert')).toBeInTheDocument();
  });

  it('pauses polling while the tab is hidden and refetches immediately when visible again', async () => {
    vi.useFakeTimers();
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => mockFetchResponse([]));

    render(<App />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    fireEvent(document, new Event('visibilitychange'));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(90000);
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    await act(async () => {
      fireEvent(document, new Event('visibilitychange'));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it('skips reparsing when polled payload is unchanged', async () => {
    vi.useFakeTimers();
    const events = [
      {
        cluster: 'p-aks',
        alertname: 'DiskFull',
        namespace: 'prod',
        message: 'Disk 95%',
        severity: 'warning',
        triggered: 'Mon, 01 12:00',
        logs: ['No logs...'],
      },
    ];
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => mockFetchResponse(events));
    const parseSpy = vi.spyOn(JSON, 'parse');

    render(<App />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(parseSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30000);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    expect(parseSpy).toHaveBeenCalledTimes(1);
  });

  it('lazy-loads pod logs from /api/logs on click and caches them across toggles', async () => {
    const events = [
      {
        cluster: 'p-aks',
        alertname: 'PodCrashLooping',
        namespace: 'prod',
        pod: 'api-pod-1',
        message: 'Pod restarted',
        severity: 'critical',
        triggered: 'Mon, 01 12:00',
      },
    ];
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((url) => {
      if (url === '/api/events') {
        return mockFetchResponse(events);
      }
      if (url === '/api/logs?cluster=p-aks&pod=api-pod-1') {
        return mockFetchResponse(['lazy log line 1', 'lazy log line 2']);
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);

    expect(await screen.findByText('PodCrashLooping')).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByText('PodCrashLooping'));
    expect(await screen.findByText('lazy log line 1')).toBeInTheDocument();
    expect(screen.getByText('lazy log line 2')).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(2);

    // Collapsing and re-expanding uses cached logs without re-fetching
    fireEvent.click(screen.getByText('PodCrashLooping'));
    fireEvent.click(screen.getByText('PodCrashLooping'));
    expect(screen.getByText('lazy log line 1')).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });

  it('displays error message when fetch fails while preserving initial white background', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('Network error'));

    render(<App />);

    expect(await screen.findByText('Could not fetch data')).toBeInTheDocument();
    expect(screen.getByText('Last updated; none')).toBeInTheDocument();
    expect(document.body.style.backgroundColor).toBe('white');
  });
});
