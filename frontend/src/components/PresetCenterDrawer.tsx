import { Drawer, Tabs } from 'antd';
import { useEffect, useState } from 'react';
import { type PresetComposition, type PresetCompositionResult } from '../api';
import {
  loadPresetCenterState,
  savePresetCenterState,
} from '../presetLibraryState';
import type { PresetAssetSelection } from '../stores/presetAssetStore';
import CharacterAppearanceModal, {
  type CharacterAppearanceResult,
} from './CharacterAppearanceModal';
import PresetAssetWorkshopPanel from './PresetAssetWorkshopPanel';
import PresetCompositionDrawer, {
  type PresetCompositionApplyMode,
  type PresetCompositionInitialSelection,
} from './PresetCompositionDrawer';
import PresetLibraryPanel, {
  type PresetLibraryApplyOptions,
  type PresetLibraryItem,
} from './PresetLibraryPanel';

export interface PresetCenterDrawerProps {
  open: boolean;
  onClose: () => void;
  onApply?: (
    kind: string,
    item: PresetLibraryItem,
    options: PresetLibraryApplyOptions,
  ) => void;
  onAddToComposition?: (kind: string, item: PresetLibraryItem) => void;
  onManageThumbnail?: (kind: string, item: PresetLibraryItem) => void;
  onApplyComposition?: (
    result: PresetCompositionResult,
    composition: PresetComposition,
    mode: PresetCompositionApplyMode,
  ) => void;
  onCompositionInitialSelection?: PresetCompositionInitialSelection | null;
  onManageCompositionThumbnail?: (selection: PresetAssetSelection) => void;
  onApplyCharacter?: (apply: {
    scope: 'current' | 'all';
    result: CharacterAppearanceResult;
  }) => void;
  onManageCharacterThumbnail?: (selection: PresetAssetSelection) => void;
}

export default function PresetCenterDrawer({
  open,
  onClose,
  onApply,
  onAddToComposition,
  onManageThumbnail,
  onApplyComposition,
  onCompositionInitialSelection,
  onManageCompositionThumbnail,
  onApplyCharacter,
  onManageCharacterThumbnail,
}: PresetCenterDrawerProps) {
  const [activeSection, setActiveSection] = useState(
    () => loadPresetCenterState().activeSection,
  );

  useEffect(() => {
    savePresetCenterState({ activeSection });
  }, [activeSection]);

  const items = [
    {
      key: 'browse',
      label: '浏览预设',
      children: (
        <PresetLibraryPanel
          variant="drawer"
          onApply={onApply}
          onAddToComposition={onAddToComposition}
          onManageThumbnail={onManageThumbnail}
        />
      ),
    },
    {
      key: 'composition',
      label: '预设组合',
      children: (
        <PresetCompositionDrawer
          embedded
          open
          onClose={() => undefined}
          onApply={(result, composition, mode) => {
            onApplyComposition?.(result, composition, mode);
          }}
          onManageThumbnail={onManageCompositionThumbnail}
          initialSelection={onCompositionInitialSelection}
        />
      ),
    },
    {
      key: 'workshop',
      label: '预设工坊',
      children: <PresetAssetWorkshopPanel />,
    },
    {
      key: 'character',
      label: '角色工具',
      children: (
        <CharacterAppearanceModal
          embedded
          open
          onClose={() => undefined}
          onApply={(apply) => {
            onApplyCharacter?.(apply);
          }}
          onManageThumbnail={onManageCharacterThumbnail}
        />
      ),
    },
  ];

  return (
    <Drawer
      title="预设选择器"
      width="min(1280px, 96vw)"
      open={open}
      onClose={onClose}
      destroyOnClose={false}
      className="preset-center-drawer"
    >
      <Tabs
        className="preset-center-tabs"
        activeKey={activeSection}
        items={items}
        onChange={setActiveSection}
      />
    </Drawer>
  );
}
