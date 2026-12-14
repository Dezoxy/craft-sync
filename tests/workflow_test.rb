require "minitest/autorun"
require "open3"
require "tmpdir"
require "yaml"

class WorkflowTest < Minitest::Test
  WORKFLOW = YAML.load_file(File.expand_path("../.github/workflows/publish.yml", __dir__))
  JOB = WORKFLOW.fetch("jobs").fetch("publish")
  SHA = "a" * 40

  def test_previews_and_applies_have_separate_queues
    lock = JOB.fetch("concurrency")
    group = lock.fetch("group")
    preview = group.gsub('${{ inputs.apply }}', "false")
    apply = group.gsub('${{ inputs.apply }}', "true")
    refute_equal preview.downcase, apply.downcase
    assert_includes apply, '${{ github.repository }}'
    assert_equal false, lock.fetch("cancel-in-progress")
    assert_equal "max", lock.fetch("queue")
  end

  def test_prepare_receives_images_directory_only_when_artifact_is_named
    # Psych interprets the unquoted YAML key "on" as true.
    inputs = WORKFLOW.fetch(true).fetch("workflow_call").fetch("inputs")
    assert_equal "string", inputs.fetch("images_artifact").fetch("type")
    assert_equal "", inputs.fetch("images_artifact").fetch("default")

    steps = JOB.fetch("steps")
    download_index = steps.index { |step| step.fetch("uses", "").start_with?("actions/download-artifact@") }
    download = steps.fetch(download_index)
    prepare = steps.fetch(download_index + 1)
    assert_equal "actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c", download.fetch("uses")
    assert_equal "inputs.images_artifact != ''", download.fetch("if")
    assert_equal({
      "name" => '${{ inputs.images_artifact }}',
      "path" => '${{ runner.temp }}/craft-images'
    }, download.fetch("with"))
    assert_equal '${{ inputs.images_artifact }}', prepare.fetch("env").fetch("IMAGES_ARTIFACT")

    Dir.mktmpdir do |dir|
      python = File.join(dir, "python3")
      File.write(python, "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
      File.chmod(0o700, python)
      runner_temp = File.join(dir, "runner temp")
      env = { "PATH" => "#{dir}:#{ENV.fetch('PATH')}", "RUNNER_TEMP" => runner_temp,
              "MANIFEST" => "docs/publish manifest.json" }
      expected = ["-I", "publisher/publisher.py", "prepare", "--root", "source",
                  "--manifest", env.fetch("MANIFEST"), "--stage", "#{runner_temp}/craft-sync-stage"]
      { "" => [], "selected-pngs" => ["--images", "#{runner_temp}/craft-images"] }.each do |name, extra|
        output, error, status = Open3.capture3(env.merge("IMAGES_ARTIFACT" => name),
                                               "bash", "-eo", "pipefail", "-c", prepare.fetch("run"))
        assert status.success?, error
        assert_equal expected + extra, output.lines(chomp: true)
      end
    end
  end

  def test_only_a_fresh_apply_can_reach_craft
    steps = JOB.fetch("steps")
    guard_index = steps.index { |step| step["id"] == "freshness" }
    guard = steps.fetch(guard_index)
    apply = steps.fetch(guard_index + 1)
    assert_equal "inputs.apply", guard.fetch("if")
    assert_equal "inputs.apply && steps.freshness.outputs.current == 'true'", apply.fetch("if")
    assert_includes apply.fetch("run"), "publisher/publisher.py apply"

    Dir.mktmpdir do |dir|
      gh = File.join(dir, "gh")
      File.write(gh, "#!/bin/sh\nprintf '%s\\n' \"$MOCK_HEAD\"\nexit \"$MOCK_STATUS\"\n")
      File.chmod(0o700, gh)
      output = File.join(dir, "output")
      env = { "PATH" => "#{dir}:#{ENV.fetch('PATH')}", "GITHUB_OUTPUT" => output,
              "GITHUB_REPOSITORY" => "example/catalogue", "GITHUB_REF" => "refs/heads/main",
              "GITHUB_SHA" => SHA }
      [
        ["current", "main\t#{SHA}", 0, true, "current=true\n"],
        ["stale rerun", "main\t#{'b' * 40}", 0, true, ""],
        ["default branch renamed", "trunk\t#{SHA}", 0, true, ""],
        ["lookup failed", "", 1, false, ""],
        ["incomplete reply", "main", 0, false, ""]
      ].each do |label, head, exit_code, succeeds, expected|
        File.write(output, "")
        _, err, status = Open3.capture3(env.merge("MOCK_HEAD" => head, "MOCK_STATUS" => exit_code.to_s),
                                        "bash", "-eo", "pipefail", "-c", guard.fetch("run"))
        assert_equal succeeds, status.success?, "#{label}: #{err}"
        assert_equal expected, File.read(output), label
      end
    end
  end
end
