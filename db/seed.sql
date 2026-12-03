-- Reference rows the sync needs. Safe to run again.
-- dim.ga4_channel = チャネル定義 sheet of 通販5カテゴリ集計 (NULL class = counted in 全体 only).
INSERT INTO dim.ga4_channel (channel_name, channel_class) VALUES
  ('AI Assistant', NULL), ('AI Traffic', NULL), ('Affiliates', NULL), ('Audio', NULL),
  ('Cross-network', 'Paid'), ('Direct', 'Direct'), ('Display', 'Paid'), ('Email', NULL),
  ('Mobile Push Notifications', NULL), ('Organic Search', 'Organic'), ('Organic Shopping', NULL),
  ('Organic Social', NULL), ('Organic Video', NULL), ('Paid Other', 'Paid'), ('Paid Search', 'Paid'),
  ('Paid Shopping', 'Paid'), ('Paid Social', 'Paid'), ('Paid Video', 'Paid'), ('Referral', NULL),
  ('SMS', NULL), ('Unassigned', NULL)
ON CONFLICT (channel_name) DO NOTHING;

-- Reviewed 2026-12-02: GA4 splits the GALLERIA / THIRDWAVE social accounts out of Organic Social.
-- Treated like Organic Social (not organic search), so counted in 全体 only.
INSERT INTO dim.ga4_channel (channel_name, channel_class, is_reviewed) VALUES
  ('Organic Social - GALLERIA', NULL, true), ('Organic Social - THIRDWAVE', NULL, true)
ON CONFLICT (channel_name) DO UPDATE SET channel_class = NULL, is_reviewed = true;

INSERT INTO dim.site_area (area) VALUES ('全体'), ('PC'), ('DIY'), ('中古販売'), ('中古買取'), ('サービス')
ON CONFLICT DO NOTHING;
