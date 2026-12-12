import { definePlugin } from '@decky/api';
import { handleResume } from './services/api';
import { ErrorBoundary } from '@decky/ui';
import { FaNetworkWired } from './components/ui/icons';
import { useEffect, useRef, useState } from 'react';
import { ConfiguredLayout } from './components/layouts/ConfiguredLayout';
import { SetupLayout } from './components/layouts/SetupLayout';
import { usePluginPanelState } from './hooks/usePluginPanelState';
import { t } from './utils/i18n';

function Content() {
  const {
    layout,
    configSummary,
    connection,
    options,
    isLoading,
    configVersion,
    saveConfig,
    resetConfig,
    toggleConnection,
    toggleTUNMode,
    toggleKillSwitch,
    deactivateKillSwitch,
    checkTUNPrivileges,
  } = usePluginPanelState();

  const [vlessUrl, setVlessUrl] = useState('');
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const saveSuccessTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (saveSuccessTimerRef.current !== null) {
        clearTimeout(saveSuccessTimerRef.current);
        saveSuccessTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (layout === 'setup') {
      if (saveSuccessTimerRef.current !== null) {
        clearTimeout(saveSuccessTimerRef.current);
        saveSuccessTimerRef.current = null;
      }
      // Intentional one-time form reset when entering the setup layout.
      setSaveError(null);
      setSaveSuccess(null);
      setVlessUrl('');
    }
  }, [layout]);

  const handleSave = async () => {
    setSaveError(null);
    setSaveSuccess(null);
    if (saveSuccessTimerRef.current !== null) {
      clearTimeout(saveSuccessTimerRef.current);
      saveSuccessTimerRef.current = null;
    }
    setIsSaving(true);
    try {
      const result = await saveConfig(vlessUrl);
      if (result.success) {
        setSaveSuccess('Configuration saved');
        saveSuccessTimerRef.current = setTimeout(() => {
          setSaveSuccess(null);
          saveSuccessTimerRef.current = null;
        }, 3000);
      } else {
        setSaveError(result.error || 'Failed to save configuration');
      }
    } catch {
      setSaveError(t('common.netErr'));
    } finally {
      setIsSaving(false);
    }
  };

  if (isLoading && layout === 'setup') {
    return <div style={{ padding: '10px', color: '#8f98a0' }}>Loading…</div>;
  }

  return (
    <>
      {layout === 'setup' ? (
        <SetupLayout
          vlessUrl={vlessUrl}
          onVlessUrlChange={setVlessUrl}
          onSave={handleSave}
          isSaving={isSaving}
          error={saveError}
          successMessage={saveSuccess}
        />
      ) : (
        <ConfiguredLayout
          configSummary={configSummary}
          configVersion={configVersion}
          connection={connection}
          options={options}
          onToggleConnection={toggleConnection}
          onToggleTUNMode={toggleTUNMode}
          onCheckTUNPrivileges={checkTUNPrivileges}
          onToggleKillSwitch={toggleKillSwitch}
          onDeactivateKillSwitch={deactivateKillSwitch}
          onResetConfig={resetConfig}
        />
      )}
    </>
  );
}

// New Decky API: definePlugin takes no arguments
// https://wiki.deckbrew.xyz/en/plugin-dev/new-api-migration
export default definePlugin(() => {
  console.log('Xray Decky plugin initializing');

  // Suspend/resume is a top failure source for proxying on the Deck: the
  // TUN default route can vanish while xray-core keeps running. Let the
  // backend repair routing every time the device wakes up.
  const resumeRegistration = SteamClient?.System?.RegisterForOnResumeFromSuspend?.(() => {
    handleResume().catch((err) => console.error('Xray Decky: resume handling failed', err));
  });

  return {
    name: 'Xray Decky',
    content: (
      <ErrorBoundary>
        <Content />
      </ErrorBoundary>
    ),
    icon: <FaNetworkWired />,
    onDismount() {
      console.log('Xray Decky plugin unloading');
      resumeRegistration?.unregister();
    },
  };
});
