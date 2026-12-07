// Both jobs use a dedicated, single-executor test agent without lab credentials.
pipeline {
  agent none
  options {
    skipDefaultCheckout()
    disableConcurrentBuilds()
    buildDiscarder(logRotator(daysToKeepStr: '90', artifactDaysToKeepStr: '90'))
  }
  stages {
    stage('Baseline and mutation gate') {
      steps {
        script {
          def pr = env.JOB_NAME.startsWith('iot-mutation-pr/') && env.CHANGE_ID
          if (!pr && env.JOB_NAME != 'iot-mutation-nightly') {
            error('Use a configured mutation PR or nightly job')
          }
          // Bound both agent queue time and execution.
          timeout(time: 9, unit: 'HOURS') {
            node('iot-mutation') {
              dir("mutation-${env.BUILD_NUMBER}") {
                try {
                  checkout scm
                  withEnv(["MUTATION_MODE=${pr ? 'pr' : 'nightly'}"]) {
                    sh '''set -eu
                      base=
                      if [ "$MUTATION_MODE" = pr ]; then
                        if git check-ref-format "refs/heads/${CHANGE_TARGET:-}" &&
                           git fetch --no-tags origin "refs/heads/$CHANGE_TARGET:refs/iot-mutation/target"; then
                          base=$(git rev-parse refs/iot-mutation/target)
                        else
                          echo 'PR target unavailable; running every campaign.'
                        fi
                      fi
                      set -- --mode "$MUTATION_MODE" --output mutation-report --python-dir /opt/iot-mutation
                      if [ -n "$base" ]; then set -- "$@" --base "$base"; fi
                      /opt/iot-mutation/api/bin/python -B scripts/ci-mutation.py "$@"
                    '''
                  }
                } finally {
                  archiveArtifacts artifacts: 'mutation-report/**', allowEmptyArchive: true, fingerprint: true
                  deleteDir()
                }
              }
            }
          }
        }
      }
    }
  }
}
