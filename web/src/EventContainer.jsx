import React, { memo, useCallback, useEffect, useMemo, useState } from 'react';
import './style.css';

export function getBackgroundColor(severity) {
  switch (severity) {
    case 'none':
      return '#00b7bf';
    case 'ok':
      return '#00E30F';
    case 'warning':
      return '#ffb744';
    case 'critical':
      return '#ed1f28';
    default:
      return 'lightslategray';
  }
}

const EventRow = memo(function EventRow({ event }) {
  const [logsVisible, setLogsVisible] = useState(false);
  const [fetchedLogs, setFetchedLogs] = useState(null);
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [logError, setLogError] = useState(false);

  const background = getBackgroundColor(event.severity);
  const toggleLogs = useCallback(() => {
    setLogsVisible((visible) => !visible);
  }, []);
  const rowStyle = useMemo(() => ({ cursor: 'pointer', background }), [background]);
  const logRowStyle = useMemo(() => ({ background, borderTop: 'none' }), [background]);

  const hasInlineLogs = Array.isArray(event.logs);
  const canFetchLogs = !hasInlineLogs && Boolean(event.pod);
  const logTargetKey = canFetchLogs ? `${event.cluster ?? ''}|${event.pod}` : null;
  const cachedLogsForTarget = fetchedLogs && fetchedLogs.key === logTargetKey ? fetchedLogs.lines : null;

  useEffect(() => {
    if (!logsVisible || !canFetchLogs || cachedLogsForTarget !== null) {
      return undefined;
    }

    const controller = new AbortController();
    setLoadingLogs(true);
    setLogError(false);

    const params = new URLSearchParams({
      cluster: event.cluster ?? '',
      pod: event.pod,
    });

    fetch(`/api/logs?${params.toString()}`, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        return response.json();
      })
      .then((lines) => {
        if (!controller.signal.aborted) {
          setFetchedLogs({
            key: logTargetKey,
            lines: Array.isArray(lines) ? lines : [],
          });
          setLoadingLogs(false);
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted && error?.name !== 'AbortError') {
          setLogError(true);
          setLoadingLogs(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [logsVisible, canFetchLogs, cachedLogsForTarget, event.cluster, event.pod, logTargetKey]);

  let logs;
  if (hasInlineLogs) {
    logs = event.logs;
  } else if (cachedLogsForTarget !== null) {
    logs = cachedLogsForTarget;
  } else if (logError) {
    logs = ['ERROR: Failed to fetch logs...'];
  } else if (loadingLogs) {
    logs = ['Loading logs...'];
  } else {
    logs = [];
  }

  return (
    <>
      <tr onClick={toggleLogs} style={rowStyle}>
        <td className="bold" data-label="Cluster">{event.cluster}</td>
        <td data-label="Alertname">{event.alertname}</td>
        <td className="bold" data-label="Namespace">{event.namespace}</td>
        <td data-label="Message">{event.message}</td>
        <td className="bold" data-label="Triggered">{event.triggered}</td>
      </tr>
      {logsVisible ? (
        <tr style={logRowStyle}>
          <td colSpan={5}>
            <div className="logRow">
              {logs.map((line, index) => (
                <div key={`${event.alertname}-log-${index}`}>{line}</div>
              ))}
            </div>
          </td>
        </tr>
      ) : null}
    </>
  );
});

const EventContainer = memo(function EventContainer({ events }) {
  const keyedEvents = useMemo(() => {
    const seen = new Map();
    return events.map((event) => {
      const baseKey = `${event.cluster ?? ''}|${event.namespace ?? ''}|${event.alertname ?? ''}|${event.pod ?? ''}|${event.triggered ?? ''}|${event.message ?? ''}`;
      const count = seen.get(baseKey) ?? 0;
      seen.set(baseKey, count + 1);
      return {
        key: count === 0 ? baseKey : `${baseKey}|${count}`,
        event,
      };
    });
  }, [events]);

  return events.length === 0 ? (
    <div className="noEventsContainer">
      <h2>Everything is probably alright</h2>
    </div>
  ) : (
    <div style={{ overflow: 'auto' }}>
      <table>
        <thead>
          <tr id="eventContainer">
            <th className="cluster">Cluster</th>
            <th>Alertname</th>
            <th className="ns">Namespace</th>
            <th className="message">Message</th>
            <th className="triggered">Triggered</th>
          </tr>
        </thead>
        <tbody>
          {keyedEvents.map(({ key, event }) => (
            <EventRow key={key} event={event} />
          ))}
        </tbody>
      </table>
    </div>
  );
});

export default EventContainer;
