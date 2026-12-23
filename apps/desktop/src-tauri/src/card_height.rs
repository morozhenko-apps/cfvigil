//! Shared card geometry bounds for the native window and Wayland layer shell.
pub const COMPACT_HEIGHT: f64 = 92.0;
pub const EXPANDED_HEIGHT: f64 = 510.0;
pub const MIN_EXPANDED_HEIGHT: f64 = COMPACT_HEIGHT + 50.0;

pub fn validate_popup_height(height: i32) -> Result<(), String> {
    if height != COMPACT_HEIGHT as i32
        && !(MIN_EXPANDED_HEIGHT as i32..=EXPANDED_HEIGHT as i32).contains(&height)
    {
        return Err("Invalid popup height".into());
    }
    Ok(())
}


#[cfg(test)]
mod resize_tests {
    use super::*;

    #[test]
    fn bounded_content_heights_match_native_command() {
        assert!(validate_popup_height(COMPACT_HEIGHT as i32).is_ok());
        for height in 142..=510 {
            assert!(validate_popup_height(height).is_ok(), "rejected bounded height {height}");
        }
        for height in [i32::MIN, 0, 91, 93, 141, 511, i32::MAX] {
            assert!(validate_popup_height(height).is_err(), "accepted invalid height {height}");
        }
    }
}
