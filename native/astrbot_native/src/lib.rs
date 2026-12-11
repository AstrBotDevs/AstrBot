use pyo3::prelude::*;
use pyo3::types::PyString;

const GIL_RELEASE_THRESHOLD_BYTES: usize = 64 * 1024;

fn count_tokens(text: &str) -> usize {
    if text.is_ascii() {
        return (text.len() as f64 * 0.3) as usize;
    }
    let (mut cjk, mut emoji, mut other) = (0usize, 0usize, 0usize);
    for ch in text.chars() {
        match ch {
            '\u{4e00}'..='\u{9fff}' => cjk += 1,
            '\u{200d}'
            | '\u{2600}'..='\u{27bf}'
            | '\u{fe00}'..='\u{fe0f}'
            | '\u{1f000}'..='\u{1faff}' => emoji += 1,
            _ => other += 1,
        }
    }
    (cjk as f64 * 0.6 + emoji as f64 * 2.0 + other as f64 * 0.3) as usize
}

#[pyfunction]
fn estimate_tokens(py: Python<'_>, text: &Bound<'_, PyString>) -> PyResult<usize> {
    let s = text.to_str()?;
    if s.len() < GIL_RELEASE_THRESHOLD_BYTES {
        return Ok(count_tokens(s));
    }
    let owned = s.to_owned();
    Ok(py.detach(move || count_tokens(&owned)))
}

#[pymodule]
fn astrbot_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(estimate_tokens, m)?)
}
