import React, { useEffect, useRef, useState } from 'react';
import EventContainer from './EventContainer';
import './style.css';

const POLL_INTERVAL_MS = 30000;

function getMostSevereAlert(events) {
  let hasWarning = false;
  for (let i = 0; i < events.length; i += 1) {
    const { severity } = events[i];
    if (severity === 'critical') {
      return 'critical';
    }
    if (severity === 'warning') {
      hasWarning = true;
    }
  }
  return hasWarning ? 'warning' : 'ok';
}

function getBackgroundColor(events) {
  switch (getMostSevereAlert(events)) {
    case 'none':
      return '#747474';
    case 'ok':
      return '#86C232';
    case 'warning':
      return '#FF652F';
    case 'critical':
      return '#FC4445';
    default:
      return 'white';
  }
}

function CouldNotFetch({ lastSuccessfulFetch }) {
  let lastFetch;
  if (lastSuccessfulFetch) {
    lastFetch = lastSuccessfulFetch.toString().split(' ').slice(0, 5).join(' ');
  } else {
    lastFetch = 'none';
  }
  return (
    <>
      <p>Could not fetch data</p>
      <p>Last updated; {lastFetch}</p>
    </>
  );
}

export default function App() {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [events, setEvents] = useState([]);
  const [backgroundColor, setBackgroundColor] = useState('white');
  const lastSuccessfulFetchRef = useRef(null);
  const lastPayloadRef = useRef(null);

  useEffect(() => {
    document.body.style.backgroundColor = backgroundColor;
    return () => {
      document.body.style.backgroundColor = 'white';
    };
  }, [backgroundColor]);

  useEffect(() => {
    let active = true;
    let timeoutId = null;
    let controller = null;

    function clearScheduledPoll() {
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId);
        timeoutId = null;
      }
    }

    function scheduleNextPoll() {
      clearScheduledPoll();
      if (active && !document.hidden) {
        timeoutId = window.setTimeout(refetchData, POLL_INTERVAL_MS);
      }
    }

    async function refetchData() {
      clearScheduledPoll();
      if (controller) {
        controller.abort();
      }
      const requestController = new AbortController();
      controller = requestController;

      try {
        const response = await fetch('/api/events', {
          signal: requestController.signal,
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const payloadText = await response.text();
        if (!active || controller !== requestController) {
          return;
        }

        lastSuccessfulFetchRef.current = new Date();
        setLoading((prev) => (prev ? false : prev));
        setError((prev) => (prev ? null : prev));

        if (payloadText !== lastPayloadRef.current) {
          const nextEvents = JSON.parse(payloadText);
          lastPayloadRef.current = payloadText;
          setEvents(nextEvents);
          setBackgroundColor(getBackgroundColor(nextEvents));
        }
      } catch (fetchError) {
        if (!active || fetchError?.name === 'AbortError' || controller !== requestController) {
          return;
        }
        setLoading((prev) => (prev ? false : prev));
        setError(fetchError);
      } finally {
        if (controller === requestController) {
          controller = null;
        }
        scheduleNextPoll();
      }
    }

    function handleVisibilityChange() {
      if (document.hidden) {
        clearScheduledPoll();
      } else {
        refetchData();
      }
    }

    if (!document.hidden) {
      refetchData();
    }
    document.addEventListener('visibilitychange', handleVisibilityChange);

    return () => {
      active = false;
      clearScheduledPoll();
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      if (controller) {
        controller.abort();
      }
    };
  }, []);

  if (loading) {
    return <div>Loading...</div>;
  }

  return (
    <div>
      <div className="Header">{window.location.host}</div>
      {error && <CouldNotFetch lastSuccessfulFetch={lastSuccessfulFetchRef.current} />}
      <EventContainer events={events} />
    </div>
  );
}
