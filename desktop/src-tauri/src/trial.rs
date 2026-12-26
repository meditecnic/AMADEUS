//! Trial copies: installed next to the real app to try an experiment. They never open its data, its keys or its updates.

const PREFIX: &str = "com.amadeus.trial.";

pub(crate) fn name(identifier: &str) -> Option<&str> {
    identifier
        .strip_prefix(PREFIX)
        .filter(|name| !name.is_empty())
}

/// Runs before any thread starts. A data directory set for the real app must not reach a trial copy;
/// the backend it launches learns from AMADEUS_TRIAL to keep its keys under another name.
pub(crate) fn isolate(identifier: &str) {
    match name(identifier) {
        Some(name) => {
            std::env::remove_var("AMADEUS_DATA_DIR");
            std::env::set_var("AMADEUS_TRIAL", name);
        }
        None => std::env::remove_var("AMADEUS_TRIAL"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_trial_identifiers_are_trial_copies() {
        assert_eq!(name("com.amadeus.trial.her"), Some("her"));
        assert_eq!(name("com.amadeus.trial."), None);
        assert_eq!(name("com.amadeus.desktop"), None);
        assert_eq!(name("com.amadeus.desktop.p3test"), None);
    }

    #[test]
    fn a_trial_copy_forgets_the_data_directory_of_the_real_app() {
        std::env::set_var("AMADEUS_DATA_DIR", "X:/the/real/one");
        isolate("com.amadeus.desktop");
        assert_eq!(
            std::env::var("AMADEUS_DATA_DIR").as_deref(),
            Ok("X:/the/real/one")
        );
        assert!(std::env::var_os("AMADEUS_TRIAL").is_none());
        isolate("com.amadeus.trial.table");
        assert!(std::env::var_os("AMADEUS_DATA_DIR").is_none());
        assert_eq!(std::env::var("AMADEUS_TRIAL").as_deref(), Ok("table"));
        std::env::remove_var("AMADEUS_TRIAL");
    }
}
