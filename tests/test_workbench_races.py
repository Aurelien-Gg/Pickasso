"""Focused delayed-response regressions for the integrated browser workbench."""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from test_browser import browser_app

pytestmark = pytest.mark.skipif(os.environ.get('PICKASSO_BROWSER_TESTS') != '1', reason='Opt-in browser acceptance suite')


@pytest.fixture
def race_app(browser_app):
    from playwright.sync_api import expect
    page, workspace, jobs, temporary, errors = browser_app
    projects = []
    for name, shape in [('Race A', (7, 9, 11)), ('Race B', (3, 5, 7))]:
        path = temporary / (name + '.npy')
        np.save(path, np.arange(np.prod(shape), dtype=np.float32).reshape(shape))
        project = workspace.import_volume(path)
        project = workspace.update(project['id'], {'labels': [
            {'id': 1, 'name': name + ' original', 'color': '#6699dd'},
            {'id': 2, 'name': name + ' assigned', 'color': '#ddaa33'},
        ]})
        if name == 'Race A':
            mask = np.zeros(shape, np.uint16)
            mask[1:5, 2:5, 3:6] = 1
            project = workspace.commit_mask(project['id'], mask, 'Synthetic connected block')
        projects.append(project)
    # Expose existing integration entry points only in this intercepted test
    # response. The production file is unchanged and behavior is not replaced.
    source = (Path(__file__).parents[1] / 'pickasso' / 'static' / 'app.js').read_text()
    source += '\nwindow.__review={state,selection,refreshCurrent,selectProject,selectVolumeComponent,applyJobDialog,materials,drawAll,imageURL};\n'
    page.route('**/app.js', lambda route: route.fulfill(content_type='text/javascript', body=source))
    page.reload()
    expect(page.locator('#dataset-name')).not_to_have_text('No dataset selected')
    page.evaluate('(id)=>__review.selectProject(id)', projects[0]['id'])
    expect(page.locator('#dataset-name')).to_have_text('Race A')
    yield page, workspace, projects, errors
    assert not errors


def wait_held(page, held):
    for _ in range(100):
        if held:
            return
        page.wait_for_timeout(10)
    raise AssertionError('Expected delayed request was not issued')


def test_component_table_uses_full_3d_scope_and_assignment(race_app):
    from playwright.sync_api import expect
    page, workspace, projects, _ = race_app
    identity = projects[0]['id']
    original = np.array(workspace.mask(identity))
    page.click('[data-workspace=segment]')
    page.select_option('#selection-scope', 'volume')
    page.fill('#selection-first', '3'); page.locator('#selection-first').blur()
    page.fill('#selection-last', '3'); page.locator('#selection-last').blur()
    page.click('[data-axis=x]')
    page.select_option('#selection-scope', 'slice')
    page.click('[data-material-name="2"]')
    page.click('[data-workspace=review]')
    expect(page.locator('[data-object-select]')).to_have_count(1)
    with page.expect_response(lambda response: response.url.endswith('/selection/tasks') and response.request.method == 'POST') as response_info:
        page.click('[data-object-select]')
    request = response_info.value.request.post_data_json['data']
    assert request['axis'] == 'z' and request['scope'] == 'volume'
    assert request['first'] == 0 and request['last'] == 6
    expect(page.locator('#selection-scope')).to_have_value('volume')
    expect(page.locator('#selection-first')).to_have_value('1')
    expect(page.locator('#selection-last')).to_have_value('7')
    expect(page.locator('[data-axis=z]')).to_have_class('active')
    expect(page.locator('#selection-summary')).to_contain_text('36 voxels', timeout=15000)
    np.testing.assert_array_equal(workspace.mask(identity), original)
    expect(page.locator('#selection-assign-add')).to_be_enabled(timeout=15000)
    with page.expect_response(lambda response: response.url.endswith('/selection/tasks') and response.request.method == 'POST') as assignment_info:
        page.click('#selection-assign-add')
    assignment = assignment_info.value.request.post_data_json
    assert assignment['action'] == 'apply'
    assert assignment['data']['scope'] == 'volume' and assignment['data']['axis'] == 'z'
    assert assignment['data']['first'] == 0 and assignment['data']['last'] == 6
    expect(page.locator('#selection-assign-add')).to_be_enabled(timeout=15000)
    expected = np.where(original == 1, 2, original)
    np.testing.assert_array_equal(workspace.mask(identity), expected)
    with page.expect_response(lambda response: response.url.endswith('/undo') and response.request.method == 'POST'):
        page.click('#undo-btn')
    expect(page.locator('[data-material-visibility="2d"][data-material-id="1"]')).to_be_enabled()
    expect(page.locator('#selection-combine')).to_be_enabled()
    expect(page.locator('#selection-assign-add')).to_be_enabled()
    np.testing.assert_array_equal(workspace.mask(identity), original)


def test_project_refresh_does_not_override_newer_project_navigation(race_app):
    from playwright.sync_api import expect
    page, workspace, projects, _ = race_app
    first, second = projects
    held = []
    page.route(f'**/api/projects/{first["id"]}', lambda route: held.append(route))
    page.evaluate('()=>{window.__lateProject=__review.refreshCurrent();}')
    wait_held(page, held)
    page.click(f'[data-project="{second["id"]}"]')
    expect(page.locator('#dataset-name')).to_have_text('Race B')
    held[0].fulfill(content_type='application/json', body=json.dumps(workspace.project(first['id'])))
    assert page.evaluate('async()=>await window.__lateProject') is None
    expect(page.locator('#dataset-name')).to_have_text('Race B')
    assert page.evaluate('__review.state.project.id') == second['id']
    assert page.evaluate('__review.state.slices') == {'x': 3, 'y': 2, 'z': 1}


def test_delayed_selection_status_cannot_restore_an_old_revision(race_app):
    from playwright.sync_api import expect
    page, workspace, projects, _ = race_app
    identity = projects[0]['id']
    page.click('[data-workspace=segment]')
    old = workspace.selections.status(identity, 'z', 3)
    held = []
    def delay_first(route):
        if not held:
            held.append(route)
        else:
            route.continue_()
    page.route(f'**/api/projects/{identity}/selection?*', delay_first)
    page.evaluate('()=>{window.__lateSelection=__review.selection.refresh();}')
    wait_held(page, held)
    updated = page.evaluate("()=>__review.selection.edit({kind:'all',scope:'slice',axis:'z',index:3})")
    assert updated['count'] == 99 and updated['revision'] > old['revision']
    held[0].fulfill(content_type='application/json', body=json.dumps(old))
    assert page.evaluate('async()=>await window.__lateSelection') is None
    assert page.evaluate('__review.state.selection.revision') == updated['revision']
    expect(page.locator('#selection-summary')).to_contain_text('99 voxels')
    assert f'revision={updated["revision"]}' in page.evaluate('__review.selection.overlayURL()')


def test_job_apply_dialog_does_not_mix_classes_after_project_navigation(race_app):
    from playwright.sync_api import expect
    page, workspace, projects, _ = race_app
    first, second = projects
    page.evaluate('(id)=>__review.selectProject(id)', second['id'])
    held = []
    page.route(f'**/api/projects/{first["id"]}', lambda route: held.append(route))
    page.evaluate('''project=>{
      __review.state.jobs.push({id:'synthetic-job',project_id:project.id,project_name:project.name,status:'completed',
        settings:{first:0,last:6},created:new Date().toISOString(),message:'Synthetic saved result',result_pending:true});
      window.__lateJobDialog=__review.applyJobDialog('synthetic-job');
    }''', first)
    wait_held(page, held)
    page.click(f'[data-project="{second["id"]}"]')
    expect(page.locator('.slice-view')).to_have_attribute('data-loaded-slice', '1')
    held[0].fulfill(content_type='application/json', body=json.dumps(workspace.project(first['id'])))
    page.evaluate('async()=>await window.__lateJobDialog')
    expect(page.locator('#dataset-name')).to_have_text('Race B')
    expect(page.locator('#modal')).to_be_hidden()
    assert page.evaluate('__review.state.project.id') == second['id']


def test_snapshot_change_never_draws_previous_working_label_overlay(race_app):
    from playwright.sync_api import expect
    from pickasso import processing
    from pickasso.display import display_view
    page, workspace, projects, _ = race_app
    identity = projects[0]['id']
    frozen = workspace.save_label_snapshot(identity, 'Distinct frozen labels')
    changed = np.zeros(projects[0]['shape'], np.uint16)
    changed[3, 6:8, 7:10] = 2
    workspace.commit_mask(identity, changed, 'Different working labels')
    page.evaluate('()=>__review.refreshCurrent()')
    page.evaluate('''()=>{
      const view=__review.state.views[0],previous=view.overlay,draw=view.ctx.drawImage.bind(view.ctx);
      window.__previousOverlayDraws=0;
      view.ctx.drawImage=(image,...arguments_)=>{if(image===previous)window.__previousOverlayDraws++;return draw(image,...arguments_);};
    }''')
    held = []
    page.route(f'**/api/projects/{identity}/label-frame?**snapshot_id={frozen["id"]}*', lambda route: held.append(route))
    page.evaluate('snapshot=>{window.__snapshotNavigation=__review.materials.chooseSnapshot(snapshot);}', frozen)
    wait_held(page, held)
    count = page.evaluate('()=>{__review.drawAll();return window.__previousOverlayDraws;}')
    from pickasso.label_frames import label_frame
    image, metadata = label_frame(workspace, identity, {'axis': 'z', 'index': 3, 'snapshot_id': frozen['id']})
    held[0].fulfill(content_type='application/octet-stream', headers={'X-Pickasso-Labels': json.dumps(metadata)}, body=image)
    page.evaluate('async()=>await window.__snapshotNavigation')
    expect(page.locator('.snapshot-readonly')).to_be_visible()
    assert count == 0, 'Previous working overlay was drawn after selecting a different snapshot'


def test_late_edit_in_other_project_cannot_cancel_current_selection_refresh(race_app):
    from playwright.sync_api import expect
    page, workspace, projects, _ = race_app
    first, second = projects
    second_selection = workspace.selections.edit(second['id'], {'kind': 'all', 'scope': 'slice', 'axis': 'z', 'index': 1})
    delayed_edit, delayed_status = [], []
    def hold_edit(route):
        response = route.fetch()
        delayed_edit.append((route, response.body()))
    page.route(f'**/api/projects/{first["id"]}/selection', hold_edit)
    page.route(f'**/api/projects/{second["id"]}/selection?*', lambda route: delayed_status.append(route))
    page.evaluate("()=>{window.__otherProjectEdit=__review.selection.edit({kind:'all',scope:'slice',axis:'z',index:3});}")
    wait_held(page, delayed_edit)
    page.evaluate('(id)=>{window.__currentProjectOpen=__review.selectProject(id);}', second['id'])
    wait_held(page, delayed_status)
    expect(page.locator('#dataset-name')).to_have_text('Race B')
    delayed_edit[0][0].fulfill(content_type='application/json', body=delayed_edit[0][1])
    page.evaluate('async()=>await window.__otherProjectEdit')
    delayed_status[0].fulfill(content_type='application/json', body=json.dumps(second_selection))
    page.evaluate('async()=>await window.__currentProjectOpen')
    current = page.evaluate('__review.state.selection')
    assert current is not None, 'A delayed edit in project A invalidated the selection refresh for project B'
    assert current['count'] == 35 and current['revision'] == second_selection['revision']
    assert page.evaluate('__review.state.project.id') == second['id']
