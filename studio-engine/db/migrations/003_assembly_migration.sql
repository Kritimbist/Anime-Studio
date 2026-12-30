-- Additive enum values for assembled episode deliverables.
-- Run each ALTER TYPE outside a multi-statement transaction block.
ALTER TYPE studio.asset_type ADD VALUE IF NOT EXISTS 'episode_master';
ALTER TYPE studio.asset_type ADD VALUE IF NOT EXISTS 'episode_edl';
ALTER TYPE studio.asset_type ADD VALUE IF NOT EXISTS 'episode_manifest';

