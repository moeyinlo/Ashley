//! Small C ABI around oozextract. Build only against the pinned source documented in README.
use std::{panic::{catch_unwind, AssertUnwindSafe}, slice};

#[no_mangle]
pub unsafe extern "C" fn sp_oodle_decompress(
    source: *const u8, source_len: usize, target: *mut u8, target_len: usize,
) -> isize {
    if source.is_null() || target.is_null() { return -1; }
    match catch_unwind(AssertUnwindSafe(|| {
        oozextract::Extractor::new().read_from_slice(
            slice::from_raw_parts(source, source_len),
            slice::from_raw_parts_mut(target, target_len),
        )
    })) {
        Ok(Ok(n)) => n as isize,
        Ok(Err(_)) => -2,
        Err(_) => -3,
    }
}
