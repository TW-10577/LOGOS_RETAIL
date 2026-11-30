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

INSERT INTO dim.site_area (area) VALUES ('全体'), ('PC'), ('DIY'), ('中古販売'), ('中古買取'), ('サービス')
ON CONFLICT DO NOTHING;
