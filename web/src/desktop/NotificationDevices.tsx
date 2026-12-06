import { Bell, BellOff } from "lucide-react";
import { useEffect, useState } from "react";
import {
  desktopNotificationsEnabled,
  isDesktopRuntime,
  setDesktopNotifications,
  testDesktopNotification,
} from "../core/desktopRuntime";
import {
  disableWebPush,
  enableWebPush,
  testNotificationDevice,
  webPushSupported,
  type NotificationDevice,
} from "./notificationDevicesModel";

export function notificationStatusLabel(device: NotificationDevice | null): string {
  if (!device) return "Notifications off";
  return device.status === "delivery_failed" ? "Delivery failed" : "Notifications on";
}

export function errorText(failure: unknown): string {
  return failure instanceof Error ? failure.message : String(failure);
}

/**
 * On, Off, and Test for the device in hand. The Mac app posts through macOS;
 * a browser subscribes to Web Push. Either turns on only from this tap.
 */
export function DeviceNotificationControl({
  device,
  onChange,
}: {
  device: NotificationDevice | null;
  onChange: () => void;
}) {
  const desktop = isDesktopRuntime();
  const [desktopOn, setDesktopOn] = useState<boolean | null>(desktop ? null : false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!desktop) return;
    void desktopNotificationsEnabled()
      .then(setDesktopOn)
      .catch(() => setDesktopOn(false));
  }, [desktop]);

  const run = async (action: () => Promise<string | null>) => {
    setBusy(true);
    setMessage(null);
    try {
      setMessage(await action());
    } catch (failure) {
      setMessage(errorText(failure));
    } finally {
      setBusy(false);
      onChange();
    }
  };

  if (!desktop && !webPushSupported()) {
    return (
      <span className="device-notification-note">
        To get notifications on a phone, add RCP to its Home Screen and open it from there.
      </span>
    );
  }
  const on = desktop ? desktopOn === true : device !== null;
  const toggle = (next: boolean) =>
    void run(async () => {
      if (next === on) return null;
      if (desktop) {
        await setDesktopNotifications(next);
        setDesktopOn(next);
      } else if (on) {
        await disableWebPush(device);
      } else {
        await enableWebPush();
      }
      return null;
    });
  const disabled = busy || (desktop && desktopOn === null);
  return (
    <span className="device-notification-control">
      {on ? <Bell size={14} aria-hidden="true" /> : <BellOff size={14} aria-hidden="true" />}
      <span>
        {on && device?.status === "delivery_failed" ? "Delivery failed" : "Notifications"}
      </span>
      {on && (
        <button
          className="button ghost compact"
          type="button"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const outcome = desktop
                ? await testDesktopNotification()
                : device
                  ? (await testNotificationDevice(device.device_id)).outcome
                  : "failed";
              return outcome === "posted" ? "Test sent." : "The test could not be delivered.";
            })
          }
        >
          Test
        </button>
      )}
      <span className="device-notification-switch" role="group" aria-label="Notifications">
        <button type="button" aria-pressed={on} disabled={disabled} onClick={() => toggle(true)}>
          On
        </button>
        <button type="button" aria-pressed={!on} disabled={disabled} onClick={() => toggle(false)}>
          Off
        </button>
      </span>
      {message && <span role="status">{message}</span>}
    </span>
  );
}
