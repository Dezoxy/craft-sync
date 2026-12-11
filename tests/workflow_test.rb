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
