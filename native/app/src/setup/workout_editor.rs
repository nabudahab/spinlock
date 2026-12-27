use std::time::Instant;

use winit::keyboard::KeyCode;

use super::REDRAW;
use crate::canvas::{fit, Canvas, INK, MINT, MUTED, ORANGE, PAPER, SHADE};
use crate::font::{BIG, SMALL};
use crate::gui::{Btn, Input, Look, Ui};
use crate::workouts::{save_workout, Block, MAX_STEPS};

struct Step {
    seconds: String,
    percent: Option<String>,
}

impl Default for Step {
    fn default() -> Self {
        Self { seconds: "60".into(), percent: Some("75".into()) }
    }
}

struct Editor {
    name: String,
    steps: Vec<Step>,
    selected: usize,
    replace: Option<Btn>,
}

impl Editor {
    fn new() -> Self {
        Self { name: String::new(), steps: vec![Step::default()], selected: 0, replace: None }
    }

    fn select(&mut self, index: usize) {
        self.selected = index.min(self.steps.len() - 1);
        self.replace = None;
    }

    fn add(&mut self) {
        if self.steps.len() < MAX_STEPS {
            self.steps.insert(self.selected + 1, Step::default());
            self.select(self.selected + 1);
        }
    }

    fn delete(&mut self) {
        if self.steps.len() > 1 {
            self.steps.remove(self.selected);
            self.select(self.selected);
        }
    }

    fn edit(&mut self, field: Btn, text: Option<&str>) {
        let accepts = |c: char| {
            if field == Btn::WorkoutName {
                !c.is_control()
            } else {
                c.is_ascii_digit()
            }
        };
        if text.is_some_and(|s| !s.chars().any(accepts)) {
            return;
        }
        if field == Btn::WorkoutTarget && text.is_none() && self.steps[self.selected].percent.is_none() {
            return;
        }
        let (value, limit) = match field {
            Btn::WorkoutName => (&mut self.name, 64),
            Btn::WorkoutDuration => (&mut self.steps[self.selected].seconds, 10),
            Btn::WorkoutTarget => (self.steps[self.selected].percent.get_or_insert_default(), 10),
            _ => return,
        };
        if self.replace.take() == Some(field) {
            value.clear();
        } else if text.is_none() {
            value.pop();
        }
        if let Some(text) = text {
            let room = limit - value.chars().count();
            value.extend(text.chars().filter(|&c| accepts(c)).take(room));
        }
    }

    fn blocks(&self) -> Result<Vec<Block>, String> {
        if self.name.trim().is_empty() {
            return Err("Enter a workout name.".into());
        }
        self.steps
            .iter()
            .enumerate()
            .map(|(i, step)| {
                let seconds = step
                    .seconds
                    .parse::<u32>()
                    .ok()
                    .filter(|&s| s > 0)
                    .ok_or_else(|| format!("Enter positive seconds for step {}.", i + 1))?;
                let percent = step
                    .percent
                    .as_ref()
                    .map(|p| p.parse::<u32>().map_err(|_| format!("Enter a whole % FTP for step {} or choose Free.", i + 1)))
                    .transpose()?;
                Ok(Block { seconds, percent })
            })
            .collect()
    }
}

pub(super) fn open(ui: &mut Ui, ftp: i64) -> Option<String> {
    let mut editor = Editor::new();
    let mut problem = String::new();
    ui.set_focus(Some(Btn::WorkoutName));
    while !ui.closed() {
        if editor.replace != ui.focus() {
            editor.replace = None;
        }
        draw(ui, &editor, &problem);
        let Some(input) = ui.next(Instant::now() + REDRAW) else {
            continue;
        };
        if ui.closed() {
            return None;
        }
        problem.clear();
        match input {
            Input::Press(Btn::Back) | Input::Key(KeyCode::Escape) => return None,
            Input::Press(Btn::WorkoutSave) => match editor.blocks().and_then(|blocks| save_workout(editor.name.trim(), &blocks, ftp)) {
                Ok(path) => return Some(path),
                Err(error) => problem = error,
            },
            Input::Press(field @ (Btn::WorkoutName | Btn::WorkoutDuration | Btn::WorkoutTarget)) => {
                ui.set_focus(Some(field));
                editor.replace = Some(field);
            }
            Input::Text(field, text) => editor.edit(field, Some(&text)),
            Input::Key(KeyCode::Backspace) => {
                if let Some(field) = ui.focus() {
                    editor.edit(field, None);
                }
            }
            Input::Press(Btn::WorkoutBlock(index)) => editor.select(index),
            Input::Press(Btn::WorkoutPrev) | Input::Key(KeyCode::ArrowLeft) => editor.select(editor.selected.saturating_sub(1)),
            Input::Press(Btn::WorkoutNext) | Input::Key(KeyCode::ArrowRight) => editor.select(editor.selected + 1),
            Input::Press(Btn::WorkoutAdd) => editor.add(),
            Input::Press(Btn::WorkoutDelete) => editor.delete(),
            Input::Press(Btn::WorkoutFree) => {
                let percent = &mut editor.steps[editor.selected].percent;
                *percent = if percent.is_some() { None } else { Some("75".into()) };
                editor.replace = None;
            }
            _ => {}
        }
    }
    None
}

struct Layout {
    left: i32,
    top: i32,
    width: i32,
    chart_height: i32,
}

impl Layout {
    fn new(w: i32, h: i32) -> Self {
        let width = (w - 16).min(560);
        let chart_height = (h - 153).clamp(47, 104);
        let top = (h - (153 + chart_height)) / 2;
        Self { left: (w - width) / 2, top, width, chart_height }
    }
}

fn draw(ui: &mut Ui, editor: &Editor, problem: &str) {
    let page = ui.page();
    let Layout { left, top, width, chart_height } = Layout::new(page.w, page.h);
    let right = left + width;
    let detail_y = top + 64 + chart_height;
    page.fill(left, top + 3, width, 147 + chart_height, 0x14241f);
    let x = left + 8;
    page.text("New workout", x, top + 9, &BIG, PAPER);
    page.text("Name", x, top + 34, &SMALL, MUTED);
    field(ui, Btn::WorkoutName, [x + 30, top + 31, width - 46, 14], &editor.name, "Workout name", editor.replace);

    let step = &editor.steps[editor.selected];
    ui.canvas().text(&format!("Step {} of {}", editor.selected + 1, editor.steps.len()), x + 48, detail_y + 3, &SMALL, PAPER);
    ui.button(Btn::WorkoutPrev, x, detail_y, 18, "<", available(editor.selected > 0));
    ui.button(Btn::WorkoutNext, x + 22, detail_y, 18, ">", available(editor.selected + 1 < editor.steps.len()));
    ui.button(Btn::WorkoutAdd, right - 116, detail_y, 53, "+ Step", available(editor.steps.len() < MAX_STEPS));
    ui.button(Btn::WorkoutDelete, right - 59, detail_y, 51, "Delete", available(editor.steps.len() > 1));

    let row = detail_y + 19;
    ui.canvas().text("Seconds", x, row + 3, &SMALL, MUTED);
    field(ui, Btn::WorkoutDuration, [x + 40, row, 58, 14], &step.seconds, "0", editor.replace);
    ui.canvas().text("% FTP", x + 108, row + 3, &SMALL, MUTED);
    field(ui, Btn::WorkoutTarget, [x + 138, row, 58, 14], step.percent.as_deref().unwrap_or(""), "-", editor.replace);
    ui.button(Btn::WorkoutFree, x + 202, row, 52, "Free", if step.percent.is_none() { Look::Primary } else { Look::Plain });

    if !problem.is_empty() {
        ui.canvas().paragraph(&fit(problem, (width - 16) * 2 - 60), x, row + 17, ORANGE, width - 16);
    } else {
        ui.canvas().text("Tab moves focus. Left/right selects a step.", x, row + 18, &SMALL, MUTED);
    }
    let footer = detail_y + 61;
    ui.button(Btn::Back, x, footer, 47, "Cancel", Look::Plain);
    ui.button(Btn::WorkoutSave, right - 89, footer, 81, "Save & select", Look::Primary);

    timeline(ui, editor, x, top + 59, width - 16, chart_height);
    ui.show();
}

fn available(enabled: bool) -> Look {
    if enabled {
        Look::Plain
    } else {
        Look::Off
    }
}

fn field(ui: &mut Ui, button: Btn, rect: [i32; 4], value: &str, placeholder: &str, replace: Option<Btn>) {
    let lit = ui.hotspot(button, rect);
    let focused = ui.focus() == Some(button);
    let [x, y, w, h] = rect;
    let page = ui.canvas();
    page.fill(x, y, w, h, SHADE);
    if lit {
        page.fill(x, y + h - 1, w, 1, ORANGE);
    }
    let visible = if focused && !value.is_empty() {
        let room = ((w - 8) / SMALL.width) as usize;
        let tail: String = value.chars().skip(value.chars().count().saturating_sub(room - 1)).collect();
        if replace == Some(button) {
            page.fill(x + 3, y + 2, tail.chars().count() as i32 * SMALL.width, 10, ORANGE);
            page.plain(&tail, x + 3, y + 3, &SMALL, INK);
            return;
        }
        format!("{tail}_")
    } else if value.is_empty() {
        if focused {
            "_".into()
        } else {
            placeholder.into()
        }
    } else {
        fit(value, w - 8)
    };
    page.plain(&visible, x + 3, y + 3, &SMALL, if value.is_empty() && !focused { MUTED } else { PAPER });
}

fn timeline(ui: &mut Ui, editor: &Editor, x: i32, y: i32, width: i32, height: i32) {
    let durations: Vec<u64> = editor.steps.iter().map(|s| u64::from(s.seconds.parse::<u32>().unwrap_or(0))).collect();
    let total: u64 = durations.iter().sum();
    let targets: Vec<Option<u32>> = editor.steps.iter().map(|s| s.percent.as_ref().and_then(|p| p.parse().ok())).collect();
    let peak = targets.iter().copied().flatten().max().unwrap_or(0).max(100);
    let page = ui.canvas();
    page.text("Timeline", x, y - 11, &SMALL, MUTED);
    page.text_right(&format!("Total {}", clock(total)), x + width, y - 11, &SMALL, PAPER);
    let chart_x = x + 1;
    let chart_width = width - 2;
    let baseline = y + height - 1;
    page.fill(x, y, width, height, 0x172621);
    for quarter in 1..=4 {
        page.fill(chart_x, baseline - (height - 4) * quarter / 4, chart_width, 1, SHADE);
    }
    for (i, (start, end)) in segments(&durations, chart_width).into_iter().enumerate() {
        if end == start {
            continue;
        }
        let span = end - start;
        let x = chart_x + start;
        let bar = targets[i].map_or(5, |p| (i64::from(height - 4) * i64::from(p) / i64::from(peak)).max(2) as i32);
        let lit = ui.hotspot(Btn::WorkoutBlock(i), [x, y, span, height]);
        let selected = editor.selected == i;
        let color = if selected || lit {
            ORANGE
        } else if targets[i].is_some() {
            MINT
        } else {
            MUTED
        };
        let page = ui.canvas();
        page.fill(x, baseline - bar, (span - 1).max(1), bar, color);
        if selected {
            page.fill(x, baseline, span, 1, ORANGE);
            page.fill(x, y + 1, span, 2, ORANGE);
        }
        let label = match targets[i] {
            Some(p) => format!("{p}%"),
            None => "Free".into(),
        };
        timeline_label(page, &label, x, baseline, span, bar, color);
    }
}

fn timeline_label(page: &mut Canvas, label: &str, x: i32, baseline: i32, span: i32, bar: i32, color: u32) {
    if label.len() as i32 * SMALL.width + 6 <= span {
        let inside = bar >= 12;
        page.plain(label, x + 3, if inside { baseline - 10 } else { baseline - bar - 10 }, &SMALL, if inside { INK } else { color });
    }
}

// Give short steps a clickable strip when space allows and use the rest of the width for duration.
fn segments(durations: &[u64], width: i32) -> Vec<(i32, i32)> {
    let minimum = (u64::from(width as u32) / durations.len() as u64).min(3);
    let proportional = width as u64 - minimum * durations.len() as u64;
    let total: u64 = durations.iter().map(|&s| s.max(1)).sum();
    let mut time = 0;
    let mut start = 0;
    durations
        .iter()
        .enumerate()
        .map(|(i, &seconds)| {
            time += seconds.max(1);
            let end = (minimum * (i + 1) as u64 + proportional * time / total) as i32;
            let slot = (start, end);
            start = end;
            slot
        })
        .collect()
}

fn clock(seconds: u64) -> String {
    if seconds < 3600 {
        format!("{}:{:02}", seconds / 60, seconds % 60)
    } else {
        format!("{}:{:02}:{:02}", seconds / 3600, seconds / 60 % 60, seconds % 60)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adding_inserts_after_selection_and_deleting_preserves_a_step() {
        let mut editor = Editor::new();
        editor.steps[0].seconds = "180".into();
        editor.add();
        editor.steps[1].seconds = "90".into();
        editor.select(0);
        editor.add();
        assert_eq!(editor.selected, 1);
        assert_eq!(editor.steps[2].seconds, "90");
        editor.delete();
        assert_eq!(editor.steps[1].seconds, "90");
        editor.delete();
        editor.delete();
        assert_eq!(editor.selected, 0);
        assert_eq!(editor.steps.len(), 1);
    }

    #[test]
    fn editing_replaces_values_and_validates_required_fields() {
        let mut editor = Editor::new();
        assert!(editor.blocks().is_err());
        editor.edit(Btn::WorkoutName, Some("Tempo ride"));
        editor.replace = Some(Btn::WorkoutDuration);
        editor.edit(Btn::WorkoutDuration, Some("0"));
        assert!(editor.blocks().is_err());
        editor.replace = Some(Btn::WorkoutDuration);
        editor.edit(Btn::WorkoutDuration, Some("180"));
        editor.steps[0].percent = None;
        assert_eq!(editor.blocks().unwrap(), [Block { seconds: 180, percent: None }]);
        editor.edit(Btn::WorkoutTarget, Some("x"));
        editor.edit(Btn::WorkoutTarget, None);
        assert_eq!(editor.blocks().unwrap()[0].percent, None);
        editor.edit(Btn::WorkoutTarget, Some("95"));
        assert_eq!(editor.blocks().unwrap()[0].percent, Some(95));
    }

    #[test]
    fn compact_layout_fits_and_timeline_uses_the_available_width() {
        for (w, h) in [(320, 200), (640, 300), (960, 700)] {
            let layout = Layout::new(w, h);
            assert!(layout.width >= 304);
            assert!(layout.left + layout.width <= w);
            assert!(layout.top + layout.chart_height + 139 <= h);
            let width = layout.width - 18;
            let ranges = segments(&[60, 1, 180], width);
            assert_eq!(ranges[0].0, 0);
            assert_eq!(ranges[2].1, width);
            assert!(ranges[1].1 - ranges[1].0 >= 3);
            assert!(ranges[2].1 - ranges[2].0 > ranges[0].1);
        }
    }
}
