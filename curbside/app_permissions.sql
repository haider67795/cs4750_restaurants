-- Run as a database administrator after creating curbside_app and removing
-- its default Cloud SQL administrator role. This file grants app privileges.
-- Curbside must check session identity and ownership before it uses them.

-- Public directory, reviews, menus, and schedules.
GRANT SELECT ON restaurants.Cuisine TO 'curbside_app'@'%';
GRANT SELECT, INSERT ON restaurants.Location TO 'curbside_app'@'%';
GRANT SELECT, INSERT ON restaurants.Vendor TO 'curbside_app'@'%';
GRANT UPDATE (name, description, vendor_type, phone_number, website_url, listing_status, timezone)
    ON restaurants.Vendor TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (location_id) ON restaurants.VendorBase TO 'curbside_app'@'%';
GRANT SELECT, INSERT, DELETE ON restaurants.VendorCuisine TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (opening_time, closing_time, day_of_week), DELETE
    ON restaurants.OperatingHours TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (location_id, scheduled_start, scheduled_end, actual_start, actual_end, stop_status, notes)
    ON restaurants.OperatingStop TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (item_name, description, price, category, availability_status), DELETE
    ON restaurants.MenuItem TO 'curbside_app'@'%';

-- Customer accounts, reviews, and favorites.
GRANT SELECT (user_id, display_name, email, password_hash, joined_at),
      INSERT (display_name, email, password_hash, joined_at),
      UPDATE (display_name, email, password_hash)
    ON restaurants.`User` TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (rating, review_text, updated_at), DELETE
    ON restaurants.Review TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (saved_at), DELETE ON restaurants.Favorites TO 'curbside_app'@'%';

-- Photo attachments and vendor management. Only insert a Manages row as part
-- of creating a new vendor, using the signed-in account as the original manager.
GRANT SELECT, INSERT, DELETE ON restaurants.Photo TO 'curbside_app'@'%';
GRANT SELECT, INSERT, DELETE ON restaurants.ReviewPhoto TO 'curbside_app'@'%';
GRANT SELECT, INSERT, DELETE ON restaurants.MenuItemPhoto TO 'curbside_app'@'%';
GRANT SELECT, INSERT ON restaurants.Manages TO 'curbside_app'@'%';
GRANT SELECT, INSERT, UPDATE (permit_number, issuing_authority, permit_type, issued_date, expiration_date, document_url)
    ON restaurants.FoodPermit TO 'curbside_app'@'%';

SHOW GRANTS FOR 'curbside_app'@'%';
