-- Sample data only. The password hash is a placeholder: no one can log in with it.
INSERT INTO users (id,name,phone,role,password_hash,phone_verified) VALUES
 ('00000000-0000-0000-0000-000000000001','Rakib Hasan','01700000001','guide','PLACEHOLDER-NOT-A-REAL-HASH',true),
 ('00000000-0000-0000-0000-000000000002','Nila Chakma','01700000002','guide','PLACEHOLDER-NOT-A-REAL-HASH',true),
 ('00000000-0000-0000-0000-000000000003','Tanvir Ahmed','01700000003','guide','PLACEHOLDER-NOT-A-REAL-HASH',true),
 ('00000000-0000-0000-0000-000000000004','Mitu Akter','01700000004','guide','PLACEHOLDER-NOT-A-REAL-HASH',true),
 ('00000000-0000-0000-0000-000000000005','Shimul Das','01700000005','guide','PLACEHOLDER-NOT-A-REAL-HASH',true),
 ('00000000-0000-0000-0000-000000000009','Site Admin','01700000009','admin','PLACEHOLDER-NOT-A-REAL-HASH',true);
INSERT INTO guide_profiles (user_id,bio,areas_covered,languages,price_per_day,experience_years,verification_status,rating_avg,review_count) VALUES
 ('00000000-0000-0000-0000-000000000001','6 years guiding hill-track treks.','{Bandarban,Rangamati,Khagrachari}','{Bangla,English,Chakma}',1200,6,'verified',4.8,182),
 ('00000000-0000-0000-0000-000000000002','Village and waterfall treks around Bandarban.','{Bandarban,"Sajek Valley"}','{Bangla,English}',1400,4,'verified',4.7,96),
 ('00000000-0000-0000-0000-000000000003','Budget-friendly day hikes and local food stops.','{Bandarban}','{Bangla}',1000,3,'verified',4.6,41),
 ('00000000-0000-0000-0000-000000000004','Tea gardens, haor boat trips and heritage walks.','{Sylhet,Sreemangal}','{Bangla,English}',1000,5,'verified',4.9,130),
 ('00000000-0000-0000-0000-000000000005','Sunrise treks and hill-community homestays.','{"Sajek Valley",Rangamati}','{Bangla,English}',1400,5,'verified',4.7,77);
